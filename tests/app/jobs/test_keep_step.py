"""A kept reference in a job: the text read by OCR is written beside the video as a subtitle of its own, reused on a
second run, and a scan that finds it plans nothing more."""

from __future__ import annotations

import threading
from collections import Counter
from pathlib import Path

from showrunner.app.jobs.preview import preview
from showrunner.app.jobs.results import ResultStore
from showrunner.app.jobs.run import create_job
from showrunner.app.jobs.stages import RUNNERS, CleanupSets, SubtitlesStage, TracksStage, subtitle_phases
from showrunner.app.jobs.store import JobStore
from showrunner.app.profiles import registered  # noqa: F401
from showrunner.app.profiles.profile import Profile
from showrunner.core.cue import Cue, read_cues, write_cues
from showrunner.core.language import Language
from showrunner.core.media import Episode, MediaFile, MediaItem, SubtitleFile
from showrunner.core.track import AudioProperties, SubtitleProperties, Track, TrackKind, VideoProperties
from showrunner.stages.subtitles import Output, StepKind, SubtitlePlan, SubtitlesOptions
from showrunner.stages.subtitles.work import StepWork

TRACKS = (
    Track(0, TrackKind.VIDEO, "V_MPEGH/ISO/HEVC", video=VideoProperties(1920, 1080)),
    Track(1, TrackKind.AUDIO, "A_AC3", Language("eng"), audio=AudioProperties(6)),
    Track(2, TrackKind.SUBTITLE, "S_HDMV/PGS", Language("eng"), subtitle=SubtitleProperties(text_based=False)),
)


def test_the_text_read_by_ocr_is_written_beside_and_not_planned_again(tmp_path: Path) -> None:
    video = tmp_path / "Show Name - S01E01.mkv"
    video.write_bytes(b"matroska")
    item = MediaItem(Episode("Show Name", 1, 1), MediaFile(video, "matroska", tracks=TRACKS))
    options = SubtitlesOptions(reference_settings={"text": "keep"}, output=Output.REPLACE)
    profile = Profile.defaults("Test").with_options("subtitles", options)
    ran: Counter[StepKind] = Counter()

    def ocr(work: StepWork, cancel: threading.Event | None) -> None:
        ran[work.step.kind] += 1
        write_cues(work.output, [Cue(1.0, 3.0, "Hello")])

    runners = {StepKind.OCR: ocr, StepKind.KEEP: RUNNERS[StepKind.KEEP]}
    stage = SubtitlesStage(ResultStore(tmp_path / "results"), runners, CleanupSets())
    for _ in range(2):
        planned = stage.plan(item, profile)
        assert isinstance(planned.plan, SubtitlePlan)
        assert subtitle_phases(planned.plan) == ("ocr", "keep", "beside")
        assert stage.apply(planned, None).ok
    written = tmp_path / "Show Name - S01E01.en.srt"
    assert [(c.start, c.end, c.text) for c in read_cues(written)] == [(1.0, 3.0, "Hello")]
    assert ran == Counter({StepKind.OCR: 1})
    found = MediaItem(item.identity, item.file, (SubtitleFile(written, Language("eng")),))
    after = stage.plan(found, profile).plan
    assert isinstance(after, SubtitlePlan)
    assert after.finished == ()
    # A stored job holds the kept reference as planned.
    store = JobStore(tmp_path / "jobs.sqlite3")
    stages = (TracksStage(), stage)
    job = create_job(store, preview([item], profile, stages), profile, stages)
    (step,) = (s for s in store.load(job).steps if s.plan.stage == "subtitles")
    assert step.plan.plan == stage.plan(item, profile).plan
