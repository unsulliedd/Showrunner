"""The reference is cleaned with the place's sets once it is read: the starts step and the sync see the clean copy, and
a changed rule cleans it again without reading it again."""

from __future__ import annotations

import threading
from collections import Counter
from dataclasses import replace
from pathlib import Path

import pytest
from tests.stages.subtitles.test_starts import _pcm

from showrunner.app.jobs.preview import preview
from showrunner.app.jobs.results import ResultStore
from showrunner.app.jobs.run import create_job
from showrunner.app.jobs.stages import CleanupSets, SubtitlesStage, TracksStage, starts_runners, subtitle_phases
from showrunner.app.jobs.store import JobStore
from showrunner.app.profiles import registered  # noqa: F401
from showrunner.app.profiles.profile import Profile
from showrunner.core.cue import Cue, read_cues, write_cues
from showrunner.core.language import Language
from showrunner.core.media import Episode, MediaFile, MediaItem, SubtitleFile
from showrunner.core.track import AudioProperties, SubtitleProperties, Track, TrackKind, VideoProperties
from showrunner.stages.subtitles import Output, StepKind, SubtitlePlan, SubtitlesOptions, SyncEngine
from showrunner.stages.subtitles import starts as starts_module
from showrunner.stages.subtitles.clean import clean_runner
from showrunner.stages.subtitles.options import RuleSetUse
from showrunner.stages.subtitles.work import StepWork
from showrunner.stages.tracks import PairedFile, TracksOptions
from showrunner.tools.cleanit import RuleBook, RuleDef, RuleSet

TRACKS = (
    Track(0, TrackKind.VIDEO, "V_MPEGH/ISO/HEVC", video=VideoProperties(1920, 1080)),
    Track(1, TrackKind.AUDIO, "A_TRUEHD", Language("eng"), audio=AudioProperties(6)),
    Track(2, TrackKind.SUBTITLE, "S_TEXT/UTF8", Language("eng"), subtitle=SubtitleProperties()),
)


def ads(pattern: str) -> RuleSet:
    return RuleSet("Ads", (RuleDef("credit", (pattern,)),))


class Engines:
    """Reading writes a spoken cue and a credit after it; syncing copies, noting the reference it worked against."""

    def __init__(self) -> None:
        self.ran: Counter[StepKind] = Counter()
        self.against: list[Path | None] = []
        self.sources: list[Path] = []

    def __call__(self, work: StepWork, cancel: threading.Event | None) -> None:
        self.ran[work.step.kind] += 1
        if work.step.kind is StepKind.READ:
            write_cues(work.output, [Cue(1.0, 3.0, "Hello"), Cue(4.0, 6.0, "Subtitles by someone")])
        else:
            assert work.source is not None
            self.against.append(work.reference)
            self.sources.append(work.source)
            write_cues(work.output, read_cues(work.source))


@pytest.fixture
def setup(tmp_path: Path, monkeypatch) -> tuple[MediaItem, Profile, Engines, dict[str, RuleSet], SubtitlesStage]:
    video = tmp_path / "Show Name - S01E01.mkv"
    video.write_bytes(b"matroska")
    paired = tmp_path / "Show Name - S01E01.tr.srt"
    write_cues(paired, [Cue(10.0, 12.0, "merhaba")])
    subtitle = SubtitleFile(paired, Language("tur"))
    item = MediaItem(Episode("Show Name", 1, 1), MediaFile(video, "matroska", tracks=TRACKS), (subtitle,))
    options = SubtitlesOptions(sync=SyncEngine.FFSUBSYNC, cleanup={"Ads": RuleSetUse.USED})
    profile = (
        Profile.defaults("Test")
        .with_options("tracks", TracksOptions(add_paired=[PairedFile.of(subtitle)]))
        .with_options("subtitles", options)
    )
    monkeypatch.setattr(starts_module, "read_audio", lambda *a, **k: a[4].write_bytes(_pcm((1.4, 20))))
    engines = Engines()
    sets = {"Ads": ads("Subtitles by")}
    runners = {
        StepKind.READ: engines,
        StepKind.SYNC: engines,
        StepKind.CLEAN: clean_runner(lambda: RuleBook(sets)),
        **starts_runners(Path("ffmpeg")),
    }
    stage = SubtitlesStage(ResultStore(tmp_path / "results"), runners, CleanupSets(sets))
    return item, profile, engines, sets, stage


def apply(stage: SubtitlesStage, item: MediaItem, profile: Profile) -> SubtitlePlan:
    plan = stage.plan(item, profile)
    assert stage.apply(plan, None).ok
    assert isinstance(plan.plan, SubtitlePlan)
    return plan.plan


def test_the_starts_and_the_sync_see_the_reference_cleaned(setup) -> None:
    item, profile, engines, _, stage = setup
    plan = apply(stage, item, profile)
    assert subtitle_phases(plan) == ("reference", "starts", "clean", "sync")
    assert [cue.text for cue in read_cues(stage.results.cleaned(plan))] == ["Hello"]
    moved = stage.results.starts(plan)
    assert [cue.text for cue in read_cues(moved)] == ["Hello"]
    assert engines.against == [moved]


def test_a_changed_rule_cleans_the_reference_again_without_reading_it_again(setup) -> None:
    item, profile, engines, sets, stage = setup
    first = apply(stage, item, profile)
    sets["Ads"] = ads("someone")
    second = apply(stage, item, profile)
    assert stage.results.cleaned(first) != stage.results.cleaned(second)
    assert stage.results.starts(first) != stage.results.starts(second)
    assert engines.ran == Counter({StepKind.READ: 1, StepKind.SYNC: 2})


def test_a_stored_job_keeps_the_reference_s_cleaning(setup, tmp_path: Path) -> None:
    item, profile, _, _, stage = setup
    # Beside the video, so the plans are stored without a remux stage.
    beside = replace(profile.for_stage("subtitles"), output=Output.NEW_FILE)
    profile = profile.with_options("subtitles", beside).with_options("tracks", TracksOptions())
    stages = (TracksStage(), stage)
    store = JobStore(tmp_path / "jobs.sqlite3")
    job = create_job(store, preview([item], profile, stages), profile, stages)
    (step,) = (s for s in store.load(job).steps if s.plan.stage == "subtitles")
    assert isinstance(step.plan.plan, SubtitlePlan)
    assert step.plan.plan.reference is not None
    assert step.plan.plan.reference.clean is not None
    assert step.plan.plan.reference == stage.plan(item, profile).plan.reference  # type: ignore[union-attr]


def test_a_paired_reference_is_cleaned_before_its_sync_to_the_audio(setup, tmp_path: Path) -> None:
    item, profile, engines, _, stage = setup
    english = tmp_path / "Show Name - S01E01.en.srt"
    write_cues(english, [Cue(1.0, 3.0, "Hello"), Cue(4.0, 6.0, "Subtitles by someone")])
    picture = Track(2, TrackKind.SUBTITLE, "S_HDMV/PGS", Language("eng"), subtitle=SubtitleProperties(False))
    item = replace(
        item,
        file=replace(item.file, tracks=(*TRACKS[:2], picture)),
        subtitles=(*item.subtitles, SubtitleFile(english, Language("eng"))),
    )
    plan = apply(stage, item, profile)
    assert plan.reference is not None
    assert plan.reference.paired is not None
    assert plan.reference.sync is not None
    cleaned = stage.results.cleaned(plan)
    assert [cue.text for cue in read_cues(cleaned)] == ["Hello"]
    # The first sync is the reference's own, onto the audio, from the cleaned copy.
    assert engines.sources[0] == cleaned
