"""The re-split step of a job: by timing it needs no server; with AI, a re-split where a window went by timing is not
kept, so the next run asks for that window again and reuses the others."""

from __future__ import annotations

import json
import shutil
import threading
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from showrunner.app.jobs.results import ResultStore
from showrunner.app.jobs.stages import CleanupSets, SubtitlesStage
from showrunner.app.profiles import registered  # noqa: F401
from showrunner.app.profiles.profile import Profile
from showrunner.core.cue import Cue, read_cues, write_cues
from showrunner.core.language import Language
from showrunner.core.media import Episode, MediaFile, MediaItem, SubtitleFile
from showrunner.core.track import SubtitleProperties, Track, TrackKind, VideoProperties
from showrunner.stages.subtitles import (
    AiModels,
    Lines,
    Output,
    StepKind,
    SubtitlePlan,
    SubtitlesOptions,
    SyncEngine,
    TimingFix,
)
from showrunner.stages.subtitles.resplit_ai import resplit_runner
from showrunner.stages.subtitles.timing import timing_runner
from showrunner.stages.subtitles.work import StepWork
from showrunner.tools.ai import AiError, ErrorKind

TRACKS = (
    Track(0, TrackKind.VIDEO, "V_MPEGH/ISO/HEVC", video=VideoProperties(1920, 1080)),
    Track(1, TrackKind.SUBTITLE, "S_TEXT/UTF8", Language("eng"), subtitle=SubtitleProperties()),
)
# Two sentences a line, so a Turkish line is cut over its two cues.
TWO = "bir{0}. iki{0} üç{0}."
AI = AiModels("sample:9b", ("sample:9b",), window=2)
OPTIONS = SubtitlesOptions(sync=SyncEngine.FFSUBSYNC, lines=Lines.WITH_AI, output=Output.NEW_FILE)


def reading(work: StepWork, cancel: threading.Event | None) -> None:
    write_cues(work.output, [Cue(2.0 * n, 2.0 * n + 2, f"English {n}") for n in range(4)])


def in_sync(work: StepWork, cancel: threading.Event | None) -> None:
    assert work.source is not None
    shutil.copyfile(work.source, work.output)


def item(tmp_path: Path, words: str = "bir{0} iki{0} üç{0}") -> MediaItem:
    video = tmp_path / "Show Name - S01E01.mkv"
    video.write_bytes(b"matroska")
    paired = tmp_path / "Show Name - S01E01.tr.srt"
    write_cues(paired, [Cue(4.0 * n, 4.0 * n + 4, words.format(n)) for n in range(2)])
    media = MediaFile(video, "matroska", tracks=TRACKS)
    return MediaItem(Episode("Show Name", 1, 1), media, subtitles=(SubtitleFile(paired, Language("tur")),))


def stage(tmp_path: Path, backend: Any, ai: AiModels | None = AI) -> SubtitlesStage:
    runners = {
        StepKind.READ: reading,
        StepKind.SYNC: in_sync,
        StepKind.RESPLIT: resplit_runner(lambda: backend),
        StepKind.TIMING: timing_runner,
    }
    return SubtitlesStage(ResultStore(tmp_path / "results"), runners, CleanupSets(), ai=ai)


def test_by_timing_runs_without_a_server(tmp_path: Path) -> None:
    profile = Profile.defaults("Test").with_options("subtitles", replace(OPTIONS, lines=Lines.BY_TIMING))
    found = stage(tmp_path, None, ai=None)
    assert found.apply(found.plan(item(tmp_path, TWO), profile), None).ok
    written = tmp_path / "Show Name - S01E01_cleaned.tr.srt"
    assert [cue.text for cue in read_cues(written)] == ["bir0.", "iki0 üç0.", "bir1.", "iki1 üç1."]


def test_a_resplit_with_a_window_by_timing_is_not_kept_and_the_next_run_asks_for_it_again(
    tmp_path: Path, splitter: Any
) -> None:
    video, profile = item(tmp_path), Profile.defaults("Test").with_options("subtitles", OPTIONS)

    def first_cue(count: int, words: list[str]) -> str:
        """Every word on the first cue."""
        return "\n".join([f"[1]\n{' '.join(words)}", *(f"[{number}]" for number in range(2, count + 1))])

    timeout = splitter(first_cue, fail=lambda asked: AiError(ErrorKind.TIMEOUT) if asked == 2 else None)
    first = stage(tmp_path, timeout)
    plan = first.plan(video, profile)
    assert first.apply(plan, None).ok
    work = plan.plan
    assert isinstance(work, SubtitlePlan)
    (turkish,) = work.finished
    report = first.results.resplit_report(work, turkish)
    assert report is not None
    assert report.by_timing == (2,)
    # The first window as the model said, the second by timing.
    cues = read_cues(first.results.final(work, turkish))
    assert [(cue.start, cue.end, cue.text) for cue in cues] == [
        (0.0, 4.0, "bir0 iki0 üç0"),
        (4.0, 6.0, "bir1"),
        (6.0, 8.0, "iki1 üç1"),
    ]
    backend = splitter()
    again = stage(tmp_path, backend)
    assert again.apply(again.plan(video, profile), None).ok
    assert len(backend.asked) == 1
    report = again.results.resplit_report(work, turkish)
    assert report is not None
    assert (report.by_timing, report.reused) == ((), 1)


def unchanged_after(tmp_path: Path, monkeypatch: Any, revision: str) -> tuple[list[StepKind], list[bool]]:
    """The steps of a re-split by timing with its timing fixed, and whether each keeps its result's path once
    `revision` of the results module is raised."""
    options = replace(OPTIONS, lines=Lines.BY_TIMING, timing=TimingFix.FIX, timing_values={"shortest": "1"})
    found = stage(tmp_path, None, ai=None)
    plan = found.plan(item(tmp_path), Profile.defaults("Test").with_options("subtitles", options)).plan
    assert isinstance(plan, SubtitlePlan)
    (finished,) = plan.finished
    store = found.results
    kinds = [step.kind for step in finished.steps]
    before = [store.output(plan, finished, index) for index in range(len(kinds))]
    monkeypatch.setattr(f"showrunner.app.jobs.results.{revision}", -1)
    after = [store.output(plan, finished, index) for index in range(len(kinds))]
    return kinds, [old == new for old, new in zip(before, after, strict=True)]


def test_a_new_resplit_revision_renames_the_resplit_result_and_every_one_after_it(
    tmp_path: Path, monkeypatch: Any
) -> None:
    kinds, unchanged = unchanged_after(tmp_path, monkeypatch, "RESPLIT_REVISION")
    assert kinds == [StepKind.SYNC, StepKind.RESPLIT, StepKind.TIMING]
    assert unchanged == [True, False, False]


def test_a_new_revision_keeps_the_results_of_the_steps_before_it(tmp_path: Path, monkeypatch: Any) -> None:
    kinds, unchanged = unchanged_after(tmp_path, monkeypatch, "TIMING_REVISION")
    assert kinds == [StepKind.SYNC, StepKind.RESPLIT, StepKind.TIMING]
    assert unchanged == [True, True, False]


def test_a_new_sync_revision_plans_a_file_written_earlier_again(tmp_path: Path, monkeypatch: Any) -> None:
    profile = Profile.defaults("Test").with_options("subtitles", replace(OPTIONS, lines=Lines.BY_TIMING))
    found = stage(tmp_path, None, ai=None)
    episode = item(tmp_path, TWO)
    assert found.apply(found.plan(episode, profile), None).ok
    written = SubtitleFile(tmp_path / "Show Name - S01E01_cleaned.tr.srt", Language("tur"))
    scanned = replace(episode, subtitles=(*episode.subtitles, written))
    again = found.plan(scanned, profile).plan
    assert isinstance(again, SubtitlePlan)
    assert (again.finished, len(again.written_earlier)) == ((), 1)
    # The sync is not the last step, so only the revision it hands on to the re-split shows the result is old.
    monkeypatch.setattr("showrunner.app.jobs.results.SYNC_REVISION", -1)
    raised = found.plan(scanned, profile).plan
    assert isinstance(raised, SubtitlePlan)
    (finished,) = raised.finished
    assert [step.kind for step in finished.steps] == [StepKind.SYNC, StepKind.RESPLIT]
    assert (finished.target, finished.overwrites) == (written.path, True)


def test_the_meaning_model_is_among_a_resplit_s_inputs(tmp_path: Path) -> None:
    """So a re-split is made again where the model comes, goes or changes, as a sync is."""
    found = stage(tmp_path, None, ai=None)
    profile = Profile.defaults("Test").with_options("subtitles", replace(OPTIONS, lines=Lines.BY_TIMING))
    model = tmp_path / "meaning" / "model_quantized.onnx"
    model.parent.mkdir()
    model.write_bytes(b"m" * 777)
    with_model = replace(found, meaning=model)
    assert with_model.apply(with_model.plan(item(tmp_path), profile), None).ok

    def stamped(path: Path) -> bool:
        kept = json.loads(path.read_text(encoding="utf-8"))
        return isinstance(kept, list) and any(isinstance(entry, dict) and entry.get("size") == 777 for entry in kept)

    # The sync's result and the re-split's.
    assert len([path for path in (tmp_path / "results").rglob("*.json") if stamped(path)]) == 2


@pytest.mark.parametrize(
    ("language", "way", "among"),
    [("tur", Lines.BY_TIMING, True), ("tur", Lines.WITH_AI, False), ("deu", Lines.BY_TIMING, False)],
)
def test_the_turkish_word_analysis_is_an_input_only_of_a_resplit_that_cuts_by_it(
    tmp_path: Path, splitter: Any, language: str, way: Lines, among: bool
) -> None:
    """So a Turkish re-split by timing is made again where the analysis comes or goes, and no other is."""
    found = stage(tmp_path, splitter())
    profile = Profile.defaults("Test").with_options("subtitles", replace(OPTIONS, lines=way))
    bundle = tmp_path / "turkish" / "bundle.json"
    bundle.parent.mkdir()
    bundle.write_bytes(b"b" * 779)
    with_analysis = replace(found, turkish=bundle)
    episode = item(tmp_path)
    (paired,) = episode.subtitles
    episode = replace(episode, subtitles=(replace(paired, language=Language(language)),))
    assert with_analysis.apply(with_analysis.plan(episode, profile), None).ok
    kept = [path.read_text(encoding="utf-8") for path in (tmp_path / "results").rglob("*.json")]
    assert any('"size": 779' in text for text in kept) == among
