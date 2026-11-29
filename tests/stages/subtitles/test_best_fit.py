"""Best fit: each file's sync takes the engine that fits what it syncs against, or the next one that can run."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from showrunner.core.language import Language
from showrunner.core.media import SubtitleFile
from showrunner.stages.subtitles import Reference, ReferenceKind, StepKind, SubtitlesOptions, SyncEngine, best_fit
from showrunner.stages.subtitles.plan import plan_subtitles
from showrunner.stages.tracks import PairedFile, TracksOptions

TURKISH = SubtitleFile(Path("Show Name - S01E01.tr.srt"), Language("tur"))
ADD = TracksOptions(add_paired=[PairedFile.of(TURKISH)])
BEST = SubtitlesOptions(sync=SyncEngine.BEST_FIT)
AUDIO = SubtitlesOptions(sync=SyncEngine.BEST_FIT, reference=Reference(ReferenceKind.AUDIO))
ALL = {SyncEngine.FFSUBSYNC: True, SyncEngine.ALASS: True, SyncEngine.LAPSE: True}


def test_alass_fits_a_subtitle_and_lapse_the_audio() -> None:
    assert (best_fit(False), best_fit(True)) == (SyncEngine.ALASS, SyncEngine.LAPSE)
    assert (best_fit(False, ALL), best_fit(True, ALL)) == (SyncEngine.ALASS, SyncEngine.LAPSE)


def test_where_the_fit_is_missing_the_next_engine_that_can_runs() -> None:
    assert best_fit(False, {SyncEngine.FFSUBSYNC: True, SyncEngine.LAPSE: True}) == SyncEngine.LAPSE
    assert best_fit(True, {SyncEngine.FFSUBSYNC: True, SyncEngine.ALASS: True}) == SyncEngine.FFSUBSYNC
    # Without ffmpeg ffsubsync and alass cannot listen, but they still sync against a subtitle.
    deaf = {SyncEngine.FFSUBSYNC: False, SyncEngine.ALASS: False}
    assert best_fit(False, deaf) == SyncEngine.ALASS
    assert best_fit(True, deaf) == SyncEngine.LAPSE  # none can: the fit, which the plan leaves out as missing


def _sync(finished) -> SyncEngine:
    return next(step.engine for step in finished.steps if step.kind is StepKind.SYNC)


def test_each_file_syncs_with_the_engine_that_fits_its_reference_and_its_settings(b: SimpleNamespace) -> None:
    item = b.item(b.video(0), b.audio(1), b.subtitle(2), subtitles=(TURKISH,))
    settings = {"alass.split_penalty": "9", "lapse.sure_from": "5"}
    text = plan_subtitles(item, SubtitlesOptions(sync=SyncEngine.BEST_FIT, sync_settings=settings), ADD, syncs=ALL)
    (finished,) = text.finished
    step = next(step for step in finished.steps if step.kind is StepKind.SYNC)
    assert (step.engine, step.settings) == (SyncEngine.ALASS, (("split_penalty", "9"),))
    # A file whose place syncs against the audio, as an episode can choose apart from its season.
    (heard,) = plan_subtitles(item, AUDIO, ADD, syncs=ALL).finished
    assert _sync(heard) == SyncEngine.LAPSE
    (without,) = plan_subtitles(item, AUDIO, ADD, syncs={SyncEngine.FFSUBSYNC: True}).finished
    assert _sync(without) == SyncEngine.FFSUBSYNC


def test_a_paired_reference_syncs_to_the_audio_with_its_fit_and_the_file_onto_it_with_another(
    b: SimpleNamespace,
) -> None:
    english = SubtitleFile(Path("Show Name - S01E01.en.srt"), Language("eng"))
    item = b.item(b.video(0), b.audio(1), subtitles=(english, TURKISH))
    plan = plan_subtitles(item, BEST, ADD, syncs=ALL)
    assert plan.reference is not None
    assert plan.reference.paired == english
    assert plan.reference.sync is not None
    assert plan.reference.sync.engine == SyncEngine.LAPSE
    assert [_sync(finished) for finished in plan.finished] == [SyncEngine.ALASS]


def test_the_audio_s_speech_map_is_read_only_where_a_sync_is_checked_against_it() -> None:
    from showrunner.stages.subtitles import ReferenceTrack, Step, reads_speech
    from showrunner.stages.subtitles.plan import CHANNELS

    def audio(channels: int) -> ReferenceTrack:
        return ReferenceTrack(None, starts=Step(StepKind.STARTS, settings=((CHANNELS, str(channels)),)))

    assert reads_speech(audio(6))
    assert not reads_speech(audio(2))  # nothing would check the syncs, so the map is not read
    assert not reads_speech(None)
