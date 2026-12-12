"""The starts step of a job: the speech map is read once per video, the move is kept apart from the read, a changed
setting moves the starts again without reading the audio or the reference again, and the work after it runs against
the moved reference. Without ffmpeg the starts stay and the rest goes on."""

from __future__ import annotations

import threading
from collections import Counter
from dataclasses import replace
from pathlib import Path

import pytest
from tests.stages.subtitles.test_starts import _pcm

from showrunner.app.jobs.preview import preview
from showrunner.app.jobs.results import ResultStore, _digest
from showrunner.app.jobs.run import create_job
from showrunner.app.jobs.stages import CleanupSets, SubtitlesStage, TracksStage, starts_runners, subtitle_phases
from showrunner.app.jobs.store import JobStore
from showrunner.app.profiles import registered  # noqa: F401
from showrunner.app.profiles.profile import Profile
from showrunner.core.cue import Cue, read_cues, write_cues
from showrunner.core.language import Language
from showrunner.core.media import Episode, MediaFile, MediaItem, SubtitleFile
from showrunner.core.track import AudioProperties, SubtitleProperties, Track, TrackKind, VideoProperties
from showrunner.stages.subtitles import (
    Lines,
    NoStarts,
    Output,
    Reference,
    ReferenceKind,
    StepKind,
    SubtitlePlan,
    SubtitlesOptions,
    SyncEngine,
)
from showrunner.stages.subtitles import starts as starts_module
from showrunner.stages.subtitles.starts import StartsReport
from showrunner.stages.subtitles.work import StepWork
from showrunner.stages.tracks import PairedFile, TracksOptions

TRACKS = (
    Track(0, TrackKind.VIDEO, "V_MPEGH/ISO/HEVC", video=VideoProperties(1920, 1080)),
    Track(1, TrackKind.AUDIO, "A_TRUEHD", Language("eng"), audio=AudioProperties(6)),
    Track(2, TrackKind.SUBTITLE, "S_TEXT/UTF8", Language("eng"), subtitle=SubtitleProperties()),
)


class Engines:
    """Reading writes one cue that comes up 0.4 s before its speech; syncing copies, noting what it worked against."""

    def __init__(self) -> None:
        self.ran: Counter[StepKind] = Counter()
        self.against: list[Path | None] = []
        self.heard: list[Path | None] = []  # the speech map each sync was given to check its result against

    def __call__(self, work: StepWork, cancel: threading.Event | None) -> None:
        self.ran[work.step.kind] += 1
        if work.step.kind is StepKind.READ:
            write_cues(work.output, [Cue(1.0, 3.0, "Hello")])
        else:
            assert work.source is not None
            self.against.append(work.reference)
            self.heard.append(work.speech)
            write_cues(work.output, read_cues(work.source))


@pytest.fixture
def setup(tmp_path: Path, monkeypatch) -> tuple[MediaItem, Profile, Engines, SubtitlesStage, list[int]]:
    video = tmp_path / "Show Name - S01E01.mkv"
    video.write_bytes(b"matroska")
    paired = tmp_path / "Show Name - S01E01.tr.srt"
    write_cues(paired, [Cue(10.0, 12.0, "merhaba")])
    subtitle = SubtitleFile(paired, Language("tur"))
    item = MediaItem(Episode("Show Name", 1, 1), MediaFile(video, "matroska", tracks=TRACKS), (subtitle,))
    profile = (
        Profile.defaults("Test")
        .with_options("tracks", TracksOptions(add_paired=[PairedFile.of(subtitle)]))
        .with_options("subtitles", SubtitlesOptions(sync=SyncEngine.FFSUBSYNC))
    )
    reads: list[int] = []

    def read_audio(ffmpeg, video, index, channels, output, *, cancel=None) -> None:
        reads.append(index)
        output.write_bytes(_pcm((1.4, 20), (2.0, 8000), (1.0, 20)))

    monkeypatch.setattr(starts_module, "read_audio", read_audio)
    engines = Engines()
    runners = {StepKind.READ: engines, StepKind.SYNC: engines, **starts_runners(Path("ffmpeg"))}
    stage = SubtitlesStage(ResultStore(tmp_path / "results"), runners, CleanupSets())
    return item, profile, engines, stage, reads


def apply(stage: SubtitlesStage, item: MediaItem, profile: Profile) -> SubtitlePlan:
    plan = stage.plan(item, profile)
    assert stage.apply(plan, None).ok
    assert isinstance(plan.plan, SubtitlePlan)
    return plan.plan


def test_the_work_after_it_runs_against_the_moved_reference_and_a_second_run_reuses_all(setup) -> None:
    item, profile, engines, stage, reads = setup
    plan = apply(stage, item, profile)
    assert subtitle_phases(plan) == ("reference", "starts", "sync")
    moved = stage.results.starts(plan)
    assert engines.against == [moved]
    assert engines.heard == [stage.results.speech(plan)]
    assert [round(cue.start, 2) for cue in read_cues(moved)] == [1.3]
    assert stage.results.starts_report(plan) == StartsReport(1, pytest.approx(0.3))
    apply(stage, item, profile)
    assert (reads, engines.ran) == ([0], Counter({StepKind.READ: 1, StepKind.SYNC: 1}))


def test_a_changed_setting_moves_again_without_reading_the_audio_or_the_reference(setup) -> None:
    item, profile, engines, stage, reads = setup
    apply(stage, item, profile)
    options = replace(profile.for_stage("subtitles"), reference_settings={"longest_move": "0.2"})
    plan = apply(stage, item, profile.with_options("subtitles", options))
    assert (reads, engines.ran) == ([0], Counter({StepKind.READ: 1, StepKind.SYNC: 2}))
    assert stage.results.starts_report(plan) == StartsReport(0, 0.0)
    # Kept as they are: the sync works against the reference as read, and its earlier result is not taken for it.
    kept = replace(options, reference_settings={"starts": "as-they-are"})
    plan = apply(stage, item, profile.with_options("subtitles", kept))
    assert plan.reference is not None
    assert plan.reference.starts is None
    assert engines.ran[StepKind.SYNC] == 3
    assert engines.against[-1] != stage.results.starts(plan)


def test_without_ffmpeg_the_starts_stay_and_the_rest_goes_on(setup) -> None:
    item, profile, engines, stage, reads = setup
    assert starts_runners(None) == {}
    plain = SubtitlesStage(stage.results, {StepKind.READ: engines, StepKind.SYNC: engines}, CleanupSets())
    plan = apply(plain, item, profile)
    assert plan.reference is not None
    assert (plan.reference.starts, plan.reference.no_starts) == (None, NoStarts.FFMPEG)
    assert (reads, engines.ran) == ([], Counter({StepKind.READ: 1, StepKind.SYNC: 1}))
    assert engines.heard == [None]  # no speech map read, so nothing to check the sync against


def test_a_stored_job_keeps_the_starts_step_and_why_they_stay(setup, tmp_path: Path) -> None:
    item, profile, engines, stage, _ = setup
    # Beside the video, where the work reaches the paired file without Tracks adding it: no new file, so the plans are
    # stored without a remux stage.
    beside = replace(profile.for_stage("subtitles"), output=Output.NEW_FILE)
    profile = profile.with_options("subtitles", beside).with_options("tracks", TracksOptions())
    plain = SubtitlesStage(stage.results, {StepKind.READ: engines, StepKind.SYNC: engines}, CleanupSets())
    for given in (stage, plain):
        store = JobStore(tmp_path / f"jobs-{id(given)}.sqlite3")
        stages = (TracksStage(), given)
        job = create_job(store, preview([item], profile, stages), profile, stages)
        (step,) = (s for s in store.load(job).steps if s.plan.stage == "subtitles")
        assert isinstance(step.plan.plan, SubtitlePlan)
        assert step.plan.plan.reference == given.plan(item, profile).plan.reference  # type: ignore[union-attr]
    assert step.plan.plan.reference.no_starts is NoStarts.FFMPEG  # type: ignore[union-attr]


def test_against_the_audio_the_map_is_read_once_and_every_sync_is_checked_against_it(setup) -> None:
    item, profile, engines, stage, reads = setup
    audio = replace(profile.for_stage("subtitles"), reference=Reference(ReferenceKind.AUDIO))
    plan = apply(stage, item, profile.with_options("subtitles", audio))
    assert subtitle_phases(plan) == ("starts", "sync")
    assert engines.against == [None]
    assert engines.heard == [stage.results.speech(plan)]
    assert stage.results.speech(plan).read_bytes()  # the map, read from the audio
    apply(stage, item, profile.with_options("subtitles", audio))
    assert (reads, engines.ran) == ([0], Counter({StepKind.SYNC: 1}))


def test_a_map_from_a_track_with_no_centre_channel_checks_no_sync(setup) -> None:
    item, profile, engines, stage, _reads = setup
    stereo = (*TRACKS[:1], replace(TRACKS[1], audio=AudioProperties(2)), *TRACKS[2:])
    item = replace(item, file=replace(item.file, tracks=stereo))
    plan = apply(stage, item, profile)
    assert stage.results.starts_report(plan) is not None  # the starts move against it all the same
    assert engines.heard == [None]


class Silero:
    """Hears a voice everywhere, so its map is told apart from the energy map by what it holds."""

    def __init__(self) -> None:
        self.reads = 0

    def probabilities(self, pcm: bytes, cancel=None) -> list[float]:
        self.reads += 1
        return [0.9] * -(-len(pcm) // 1024)


def with_silero(stage: SubtitlesStage, engines: Engines, silero: Silero) -> SubtitlesStage:
    starts = starts_runners(Path("ffmpeg"), silero)  # type: ignore[arg-type]
    runners = {StepKind.READ: engines, StepKind.SYNC: engines, **starts}
    return SubtitlesStage(stage.results, runners, CleanupSets())


def test_with_silero_the_syncs_read_the_voice_map_on_any_track_from_the_same_audio_read(setup) -> None:
    item, profile, engines, stage, reads = setup
    silero = Silero()
    stereo = (*TRACKS[:1], replace(TRACKS[1], audio=AudioProperties(2)), *TRACKS[2:])
    item = replace(item, file=replace(item.file, tracks=stereo))
    plan = apply(with_silero(stage, engines, silero), item, profile)
    assert plan.reference is not None
    assert plan.reference.voice
    voice = stage.results.speech(plan, voice=True)
    assert voice != stage.results.speech(plan)
    assert engines.heard == [voice]
    assert all(voice.read_bytes())  # Silero's map, kept apart from the energy map
    assert (reads, silero.reads) == ([0], 1)
    # The starts moved on the energy map, as without Silero.
    assert stage.results.starts_report(plan) == StartsReport(1, pytest.approx(0.3))


def test_installing_or_removing_silero_makes_the_maps_and_syncs_again_but_not_the_reads(setup) -> None:
    item, profile, engines, stage, _reads = setup
    plan = apply(stage, item, profile)
    assert engines.heard == [stage.results.speech(plan)]
    # Installed: the kept move would skip the step, so it runs again to make the voice map; the sync, checked against
    # another map, runs again too.
    silero = Silero()
    plan = apply(with_silero(stage, engines, silero), item, profile)
    assert silero.reads == 1
    assert engines.heard[-1] == stage.results.speech(plan, voice=True)
    assert engines.ran[StepKind.SYNC] == 2
    # Removed: back on the energy map, the sync made against it before is made again.
    plan = apply(stage, item, profile)
    assert engines.heard[-1] == stage.results.speech(plan)
    assert engines.ran[StepKind.SYNC] == 3
    assert engines.ran[StepKind.READ] == 1  # the reference is read once all along


def test_the_two_maps_are_kept_apart_and_the_energy_map_keeps_its_place(tmp_path: Path, setup) -> None:
    item, profile, _engines, stage, _reads = setup
    plan = stage.plan(item, profile).plan
    assert isinstance(plan, SubtitlePlan)
    store = ResultStore(tmp_path / "results")
    assert store.speech(plan) != store.speech(plan, voice=True)
    assert store.speech(plan).name == store.speech(plan, voice=True).name == "speech.map"
    # Made of what it was made of before voice detection came, so the energy maps kept then are reused.
    assert store.speech(plan).parent.name == _digest((str(plan.video), "0", "6", 1))


def test_a_resplit_follows_the_voice_map_alone_and_is_made_again_when_silero_comes(setup) -> None:
    item, profile, engines, stage, _reads = setup
    options = replace(profile.for_stage("subtitles"), lines=Lines.BY_TIMING)
    profile = profile.with_options("subtitles", options)
    stage = SubtitlesStage(stage.results, {**stage.runners, StepKind.RESPLIT: engines}, CleanupSets())
    plan = apply(stage, item, profile)
    # The sync is checked on the energy map; the re-split, without Silero, gets no map at all.
    assert engines.heard == [stage.results.speech(plan), None]
    silero = Silero()
    with_voice = with_silero(stage, engines, silero)
    with_voice = SubtitlesStage(with_voice.results, {**with_voice.runners, StepKind.RESPLIT: engines}, CleanupSets())
    plan = apply(with_voice, item, profile)
    voice = stage.results.speech(plan, voice=True)
    assert engines.heard[-2:] == [voice, voice]
    assert engines.ran[StepKind.RESPLIT] == 2


def test_the_captions_are_read_once_after_the_starts_and_given_to_the_sync(setup, tmp_path: Path) -> None:
    item, profile, _, stage, _ = setup
    given: list[Path | None] = []
    sync = stage.runners[StepKind.SYNC]

    def syncing(work: StepWork, cancel: threading.Event | None) -> None:
        given.append(work.captions)
        sync(work, cancel)

    asked: list[tuple[Path, object]] = []

    def reader(video, holes, language, output, cancel) -> None:
        asked.append((video, holes))
        write_cues(output, [Cue(5.0, 6.0, "Hello")])

    runners = {**stage.runners, StepKind.SYNC: syncing}
    with_reader = replace(stage, runners=runners, tesseract=tmp_path / "tesseract.exe", captions=reader)
    plan = apply(with_reader, item, profile)
    assert plan.reference is not None
    found = with_reader.results.captions(plan, with_reader.results.speech(plan), "")
    assert given == [found]
    assert [video for video, _ in asked] == [item.file.path]
    assert read_cues(found) == [Cue(5.0, 6.0, "Hello")]
    # Kept: a second run reads no frame.
    apply(with_reader, item, profile)
    assert len(asked) == 1
    # Another Tesseract model is another key.
    assert with_reader.results.captions(plan, with_reader.results.speech(plan), "eng:1:2") != found
    # No reader, or no model for the reference's language: the sync gets none.
    apply(replace(stage, runners=runners), item, profile)
    assert given[-1] is None
    apply(replace(with_reader, models=("tur",)), item, profile)
    assert given[-1] is None
