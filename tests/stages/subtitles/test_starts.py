"""The reference's starts moved to the speech: the speech map made from the samples, the move of each cue, the runner
that reads the audio once, and the plan that asks for it."""

from __future__ import annotations

import itertools
import math
import random
import struct
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from showrunner.core.cue import Cue, read_cues, write_cues
from showrunner.core.language import Language
from showrunner.core.media import SubtitleFile
from showrunner.core.track import AudioProperties, ObjectAudio
from showrunner.stages.subtitles import NoStarts, ReferenceKind, Step, StepKind, SubtitlesOptions, SyncEngine
from showrunner.stages.subtitles import starts as starts_module
from showrunner.stages.subtitles.options import Reference
from showrunner.stages.subtitles.plan import checks_speech, plan_subtitles, reads_speech, speech_track
from showrunner.stages.subtitles.starts import (
    StartsReport,
    move_starts,
    read_report,
    speech_map,
    starts_runner,
    voice_map,
)
from showrunner.stages.subtitles.work import StepWork
from showrunner.stages.tracks import KindTest, PairedFile, PlannedTrack, TrackMatch, TracksOptions

RATE = 16000
TURKISH = SubtitleFile(Path("Show Name - S01E01.tr.srt"), Language("tur"))


def speech(*spans: tuple[float, float], length: float = 10.0) -> bytes:
    """A speech map with speech in each span, in seconds."""
    marks = bytearray(round(length * 100))
    for start, end in spans:
        marks[round(start * 100) : round(end * 100)] = b"\x01" * (round(end * 100) - round(start * 100))
    return bytes(marks)


def starts(cues: list[Cue], *spans: tuple[float, float], longest: float = 1.5) -> list[float]:
    return [cue.start for cue in move_starts(cues, speech(*spans), longest)]


def test_a_cue_that_opens_in_silence_comes_up_just_before_its_speech() -> None:
    cue = Cue(1.0, 4.0, "Dammit")
    (moved,) = move_starts([cue], speech((1.6, 3.0)))
    assert (round(moved.start, 2), moved.end, moved.text) == (1.5, 4.0, "Dammit")


def test_a_cue_with_speech_just_before_or_at_its_start_keeps_it() -> None:
    cue = Cue(1.0, 4.0, "")
    assert starts([cue], (0.8, 0.9), (1.6, 3.0)) == [1.0]  # speech in the 0.25 s before
    assert starts([cue], (1.05, 3.0)) == [1.0]  # speech in its first 0.1 s
    assert starts([cue], (0.0, 0.7), (1.6, 3.0)) == [pytest.approx(1.5)]  # 0.3 s before is a pause


def test_a_start_moves_no_further_than_the_longest_move() -> None:
    cue = Cue(1.0, 6.0, "")
    assert starts([cue], (3.0, 4.0)) == [1.0]
    assert starts([cue], (3.0, 4.0), longest=2.5) == [pytest.approx(2.9)]
    assert starts([cue], (3.0, 4.0), longest=0) == [1.0]


def test_a_cue_keeps_its_shortest_time_on_screen_and_never_passes_the_next() -> None:
    # Its speech comes late in it and the next cue leaves no room: it moves only as far as 0.7 s before its end allows.
    moved = move_starts([Cue(1.0, 2.0, ""), Cue(2.1, 3.0, "")], speech((1.8, 2.9)))
    assert [cue.start for cue in moved] == [pytest.approx(1.3), 2.1]
    assert [cue.end for cue in moved] == [2.0, 3.0]
    assert all(after.start >= before.end for before, after in itertools.pairwise(moved))
    # Already shorter than that, with no room either: it stays.
    assert starts([Cue(1.0, 1.5, ""), Cue(1.55, 3.0, "")], (1.3, 2.5)) == [1.0, 1.55]


def test_a_cue_early_as_a_block_moves_whole_as_far_as_the_next_allows() -> None:
    # Its voice begins after its end less 0.7 s: start and end move together, onto the voice.
    (moved,) = move_starts([Cue(1.0, 2.0, "Hi")], speech((1.8, 2.5)))
    assert (round(moved.start, 2), round(moved.end, 2)) == (1.7, 2.7)
    # The next cue stops it 0.12 s before its start.
    first, _ = move_starts([Cue(1.0, 2.0, "Hi"), Cue(2.5, 4.0, "There")], speech((1.8, 2.3), (3.0, 3.8)))
    assert (round(first.start, 2), round(first.end, 2)) == (1.38, 2.38)


def test_a_sound_description_does_not_stop_a_whole_move_unless_kept() -> None:
    cues = [Cue(1.0, 2.0, "I hate them."), Cue(2.1, 4.0, "[laughter]"), Cue(5.0, 6.0, "Next")]
    voice = speech((2.6, 3.5), (5.0, 6.0))
    line, laugh, _ = move_starts(cues, voice, longest=2.0)
    assert (round(line.start, 2), round(line.end, 2)) == (2.5, 3.5)
    # The sound description it runs into starts after it.
    assert (round(laugh.start, 2), laugh.end, laugh.text) == (3.5, 4.0, "[laughter]")
    # Kept, the sound description is the next cue, so the line moves by its start only.
    line, laugh, _ = move_starts(cues, voice, longest=2.0, keep_sounds=True)
    assert (round(line.start, 2), line.end, laugh.end) == (1.3, 2.0, 4.0)


def test_a_sound_description_a_whole_move_covers_is_left_out() -> None:
    cues = [Cue(1.0, 2.0, "I hate them."), Cue(2.1, 2.6, "(gasps)"), Cue(5.0, 6.0, "Next")]
    moved = move_starts(cues, speech((2.6, 3.5), (5.0, 6.0)), longest=2.0)
    assert [cue.text for cue in moved] == ["I hate them.", "Next"]


def test_a_sound_description_that_overlapped_before_anything_moved_stays() -> None:
    cues = [Cue(1.0, 3.0, "Words"), Cue(2.0, 4.0, "[music]")]
    assert move_starts(cues, speech((1.0, 4.0))) == cues


def test_no_speech_within_reach_leaves_the_cue() -> None:
    assert starts([Cue(1.0, 4.0, "")]) == [1.0]


def _pcm(*parts: tuple[float, int]) -> bytes:
    """Samples, each part `seconds` of noise of an amplitude; 0 is digital silence."""
    noise = random.Random(7)
    samples: list[int] = []
    for seconds, amplitude in parts:
        for index in range(round(seconds * RATE)):
            if amplitude > 1000:
                samples.append(round(amplitude * math.sin(index / 5)))
            else:
                samples.append(noise.randint(-amplitude, amplitude))
    return struct.pack(f"<{len(samples)}h", *samples)


def test_the_speech_map_marks_what_stands_over_the_noise_floor() -> None:
    found = speech_map(_pcm((0.5, 0), (0.5, 20), (0.5, 8000), (0.5, 20), (0.02, 8000), (0.5, 20)))
    assert len(found) == 252
    assert not any(found[:100])  # digital silence and the floor
    assert all(found[100:150])  # the voice
    assert not any(found[150:])  # 20 ms is a click, not speech


def test_a_silent_track_has_no_speech() -> None:
    assert speech_map(bytes(3200)) == bytes(10)


def _work(tmp_path: Path, settings: tuple[tuple[str, str], ...] = (("audio", "1"), ("channels", "6"))) -> StepWork:
    reference = tmp_path / "reference.srt"
    write_cues(reference, [Cue(0.2, 3.0, "Hello"), Cue(3.0, 5.0, "again")])
    step = Step(StepKind.STARTS, settings=settings)
    return StepWork(step, tmp_path / "video.mkv", reference, tmp_path / "speech.map", None, None, tmp_path / "out.srt")


def test_the_runner_reads_the_audio_once_and_keeps_what_it_did(tmp_path: Path, monkeypatch) -> None:
    calls = []

    def read_audio(ffmpeg, video, index, channels, output, *, cancel=None) -> None:
        calls.append((index, channels))
        output.write_bytes(_pcm((1.0, 20), (1.0, 8000), (3.0, 20)))

    monkeypatch.setattr(starts_module, "read_audio", read_audio)
    work = _work(tmp_path)
    starts_runner(Path("ffmpeg"))(work, None)
    assert calls == [(1, 6)]
    assert [round(cue.start, 2) for cue in read_cues(work.output)] == [0.9, 3.0]
    assert read_report(work.output) == StartsReport(1, pytest.approx(0.7))
    starts_runner(Path("ffmpeg"))(work, None)
    assert calls == [(1, 6)]  # the map is there: the audio is not read again
    assert not list(tmp_path.glob("**/*.pcm"))  # the samples go once mapped


def test_with_no_reference_to_move_the_runner_reads_only_the_map(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(
        starts_module, "read_audio", lambda *a, **k: a[4].write_bytes(_pcm((1.0, 20), (1.0, 8000), (3.0, 20)))
    )
    work = replace(_work(tmp_path), source=None)
    starts_runner(Path("ffmpeg"))(work, None)
    assert work.reference is not None
    assert work.reference.read_bytes()[150] == 1  # 1.5 s: speech
    assert not work.output.exists()


def _item(b: SimpleNamespace, *audio):
    return b.item(b.video(0), *audio, b.subtitle(9), subtitles=(TURKISH,))


SYNC = SubtitlesOptions(sync=SyncEngine.FFSUBSYNC)
ADD = TracksOptions(add_paired=[PairedFile.of(TURKISH)])


def test_a_text_reference_moves_its_starts_against_the_first_kept_track_in_its_language(b: SimpleNamespace) -> None:
    item = _item(b, b.audio(1, language="ger"), b.audio(2, "Commentary"), b.audio(3), b.audio(4))
    reference = plan_subtitles(item, SYNC, ADD).reference
    assert reference is not None
    # The third audio track: the German is in another language, and commentary is never read.
    assert reference.starts == Step(StepKind.STARTS, settings=(("audio", "2"), ("channels", "6")))
    longest = plan_subtitles(
        item, SubtitlesOptions(sync=SyncEngine.FFSUBSYNC, reference_settings={"longest_move": "2"}), ADD
    )
    assert longest.reference is not None
    assert longest.reference.starts is not None
    assert longest.reference.starts.settings[-1] == ("longest_move", "2")
    # None in the language: the first the new file keeps.
    other = _item(b, b.audio(1, language="ger"), b.audio(2, language="fre"))
    assert plan_subtitles(other, SYNC, ADD).reference.starts.settings[0] == ("audio", "0")  # type: ignore[union-attr]


def test_the_starts_stay_where_the_place_keeps_them_or_they_cannot_move(b: SimpleNamespace) -> None:
    item = _item(b, b.audio(1))
    kept = SubtitlesOptions(sync=SyncEngine.FFSUBSYNC, reference_settings={"starts": "as-they-are"})
    reference = plan_subtitles(item, kept, ADD).reference
    assert reference is not None
    assert (reference.starts, reference.no_starts) == (None, None)
    no_ffmpeg = plan_subtitles(item, SYNC, ADD, available=set(StepKind) - {StepKind.STARTS}).reference
    assert no_ffmpeg is not None
    assert (no_ffmpeg.starts, no_ffmpeg.no_starts) == (None, NoStarts.FFMPEG)
    silent = plan_subtitles(_item(b, b.audio(1, "Commentary")), SYNC, ADD).reference
    assert silent is not None
    assert (silent.starts, silent.no_starts) == (None, NoStarts.NO_AUDIO)
    # The rest of the work goes on either way.
    assert plan_subtitles(item, SYNC, ADD, available=set(StepKind) - {StepKind.STARTS}).finished


def test_the_audio_as_the_reference_reads_only_its_speech_map_whatever_the_place_says_of_the_starts(
    b: SimpleNamespace,
) -> None:
    item = _item(b, b.audio(1))
    for settings in ({}, {"starts": "as-they-are", "longest_move": "2", "sounds": "keep"}):
        audio = SubtitlesOptions(
            sync=SyncEngine.FFSUBSYNC, reference=Reference(ReferenceKind.AUDIO), reference_settings=settings
        )
        reference = plan_subtitles(item, audio, ADD).reference
        assert reference is not None
        assert reference.starts == Step(StepKind.STARTS, settings=(("audio", "0"), ("channels", "6")))
        assert checks_speech(reference)
    # Without ffmpeg the audio cannot be synced against either, so nothing is said about the starts.
    no_ffmpeg = plan_subtitles(item, audio, ADD, available=set(StepKind) - {StepKind.STARTS}).reference
    assert no_ffmpeg is not None
    assert (no_ffmpeg.starts, no_ffmpeg.no_starts) == (None, None)


def test_a_speech_map_from_a_track_with_no_centre_channel_checks_no_sync_without_voice_detection(
    b: SimpleNamespace,
) -> None:
    stereo = replace(b.audio(1), audio=AudioProperties(2))
    no_voice = set(StepKind) - {StepKind.VOICE}
    reference = plan_subtitles(_item(b, stereo), SYNC, ADD, available=no_voice).reference
    assert reference is not None
    assert reference.starts is not None  # the starts still move against it
    assert not reference.voice
    assert not checks_speech(reference)
    assert checks_speech(plan_subtitles(_item(b, b.audio(1)), SYNC, ADD, available=no_voice).reference)
    assert not checks_speech(None)


def test_voice_detection_checks_the_syncs_on_any_track(b: SimpleNamespace) -> None:
    for channels in (1, 2, 6):
        track = replace(b.audio(1), audio=AudioProperties(channels))
        reference = plan_subtitles(_item(b, track), SYNC, ADD).reference
        assert reference is not None
        assert reference.voice
        assert checks_speech(reference)
    # The audio as the reference reads the maps on stereo too, since they now check its syncs.
    audio = SubtitlesOptions(sync=SyncEngine.FFSUBSYNC, reference=Reference(ReferenceKind.AUDIO))
    stereo = _item(b, replace(b.audio(1), audio=AudioProperties(2)))
    assert reads_speech(plan_subtitles(stereo, audio, ADD).reference)
    no_voice = set(StepKind) - {StepKind.VOICE}
    assert not reads_speech(plan_subtitles(stereo, audio, ADD, available=no_voice).reference)
    # Where the starts are kept as they are, no map is read, so no voice either.
    kept = SubtitlesOptions(sync=SyncEngine.FFSUBSYNC, reference_settings={"starts": "as-they-are"})
    reference = plan_subtitles(_item(b, b.audio(1)), kept, ADD).reference
    assert reference is not None
    assert (reference.starts, reference.voice) == (None, False)


def test_a_paired_reference_moves_its_starts_after_its_sync(b: SimpleNamespace) -> None:
    english = SubtitleFile(Path("Show Name - S01E01.en.srt"), Language("eng"))
    item = b.item(b.video(0), b.audio(1), subtitles=(english, TURKISH))
    reference = plan_subtitles(item, SYNC, TracksOptions(add_paired=[PairedFile.of(TURKISH)])).reference
    assert reference is not None
    assert reference.paired == english
    assert reference.sync is not None
    assert reference.starts is not None


def test_a_chained_cue_that_opens_on_the_tail_of_the_line_before_waits_for_its_own_voice() -> None:
    before = Cue(0.0, 0.9, "Go on, beat it!")
    cue = Cue(1.0, 4.0, "Very funny boys")
    # The line before sounds on 0.1 s into the cue, a pause, then its own voice at 1.8 s.
    assert [c.start for c in move_starts([before, cue], speech((0.2, 1.1), (1.8, 3.0)))][1] == pytest.approx(1.7)
    # Not chained: the sound at its start is no line's tail it was put after.
    alone = Cue(0.0, 0.5, "")
    assert move_starts([alone, cue], speech((0.2, 1.1), (1.8, 3.0)))[1].start == 1.0
    # The sound runs on past 0.2 s into it, or no pause follows: it may be its own voice.
    assert move_starts([before, cue], speech((0.2, 1.3), (1.8, 3.0)))[1].start == 1.0
    assert move_starts([before, cue], speech((0.2, 1.1), (1.25, 3.0)))[1].start == 1.0


def test_a_short_word_of_its_own_just_before_its_start_is_not_a_tail() -> None:
    before = Cue(0.0, 0.95, "")
    huh = Cue(1.0, 3.0, "Huh?")
    # "Huh?" begins 0.05 s before the cue and is over 0.15 s into it: the cue is on time.
    assert move_starts([before, huh], speech((0.95, 1.15), (2.0, 2.5)))[1].start == 1.0
    # The sound of the line before ended just before it: the next voice is its own, after a pause.
    assert move_starts([before, huh], speech((0.3, 0.9), (1.6, 2.5)))[1].start == pytest.approx(1.5)


def test_automatic_reads_a_light_track_in_the_language_before_a_lossless_one(b: SimpleNamespace) -> None:
    truehd = replace(b.audio(1, "TrueHD Atmos"), codec="A_TRUEHD")
    ac3 = b.audio(2, "Dolby Digital")
    stereo = replace(b.audio(3), audio=AudioProperties(2))
    item = _item(b, truehd, ac3, stereo)
    assert speech_track(item, (), Language("eng"), TrackMatch()) == (truehd, False)  # none kept: the video's first
    kept = [PlannedTrack(t) for t in (truehd, ac3, stereo)]
    assert speech_track(item, kept, Language("eng"), TrackMatch()) == (ac3, False)
    # Without a light one, the first in the language the new file keeps; then the first kept.
    assert speech_track(item, kept[::2], Language("eng"), TrackMatch()) == (truehd, False)
    assert speech_track(item, kept[::2], Language("ger"), TrackMatch()) == (truehd, False)
    # No language, as for the audio as the reference: a light one among all kept.
    assert speech_track(item, kept, None, TrackMatch()) == (ac3, False)
    atmos = replace(ac3, codec="A_EAC3", audio=AudioProperties(6, object_audio=ObjectAudio.ATMOS))
    assert (
        speech_track(
            _item(b, truehd, atmos), [PlannedTrack(truehd), PlannedTrack(atmos)], Language("eng"), TrackMatch()
        )[0]
        == truehd
    )


def test_a_chosen_audio_group_is_read_and_a_file_without_it_falls_back(b: SimpleNamespace) -> None:
    truehd = replace(b.audio(1), codec="A_TRUEHD")
    ac3 = b.audio(2)
    item = _item(b, truehd, ac3)
    kept = [PlannedTrack(truehd), PlannedTrack(ac3)]
    lossless = TrackMatch(kind=KindTest.AUDIO, codecs=["A_TRUEHD"])
    assert speech_track(item, kept, Language("eng"), lossless) == (truehd, False)
    plan = plan_subtitles(item, replace(SYNC, speech_audio=lossless), ADD)
    assert plan.reference is not None
    assert plan.reference.starts is not None
    assert plan.reference.starts.settings[0] == ("audio", "0")
    # A file without the group: Automatic's track, said as a fallback.
    dts = TrackMatch(kind=KindTest.AUDIO, codecs=["A_DTS"])
    assert speech_track(item, kept, Language("eng"), dts) == (ac3, True)
    fallen = plan_subtitles(item, replace(SYNC, speech_audio=dts), ADD).reference
    assert fallen is not None
    assert fallen.audio_fallback


def test_the_voice_map_follows_silero_from_0_5_down_to_0_35() -> None:
    # Windows of 32 ms; a frame takes the window its middle lies in.
    chances = [0.1, 0.6, 0.4, 0.4, 0.3, 0.45, 0.1]
    found = voice_map(chances, 22)
    voiced = [index for index, mark in enumerate(found) if mark]
    # Speech from the window at 0.6 (frames 3-5) through the two at 0.4 (to frame 12), ending at 0.3; 0.45 alone
    # never starts it.
    assert voiced == list(range(3, 13))


def test_the_voice_map_drops_runs_shorter_than_30_ms_and_reads_past_the_last_window_as_silence() -> None:
    # One voiced window lays 3 frames; a lone frame at the edge of the frames counted is dropped.
    assert voice_map([0.9], 3) == b"\x01\x01\x01"
    assert voice_map([0.0, 0.0, 0.0, 0.9], 10) == bytes(10)  # the voiced window starts at frame 10, past the end
    assert voice_map([0.9], 2) == bytes(2)  # 20 ms is a click
    assert voice_map([], 4) == bytes(4)


class _Silero:
    def __init__(self, chance: float) -> None:
        self.chance = chance
        self.reads: list[int] = []

    def probabilities(self, pcm: bytes, cancel=None) -> list[float]:
        self.reads.append(len(pcm))
        return [self.chance] * -(-len(pcm) // 1024)


def test_one_audio_read_makes_both_maps_and_the_starts_move_on_the_energy_map(tmp_path: Path, monkeypatch) -> None:
    calls = []

    def read_audio(ffmpeg, video, index, channels, output, *, cancel=None) -> None:
        calls.append(index)
        output.write_bytes(_pcm((1.0, 20), (1.0, 8000), (3.0, 20)))

    monkeypatch.setattr(starts_module, "read_audio", read_audio)
    work = replace(_work(tmp_path), speech=tmp_path / "voice" / "speech.map")
    silero = _Silero(0.0)  # Silero hears no voice at all
    starts_runner(Path("ffmpeg"), silero)(work, None)  # type: ignore[arg-type]
    assert calls == [1]
    assert work.reference is not None
    assert work.speech is not None
    energy, voice = work.reference.read_bytes(), work.speech.read_bytes()
    assert len(energy) == len(voice) == 500
    assert energy[150] == 1
    assert not any(voice)
    # The move reads the energy map, whatever the voice map says.
    assert [round(cue.start, 2) for cue in read_cues(work.output)] == [0.9, 3.0]
    # Both there: nothing is read again. One gone: the audio is read once more for it alone.
    starts_runner(Path("ffmpeg"), silero)(work, None)  # type: ignore[arg-type]
    assert calls == [1]
    work.speech.unlink()
    starts_runner(Path("ffmpeg"), silero)(work, None)  # type: ignore[arg-type]
    assert calls == [1, 1]
    assert work.reference.read_bytes() == energy


def test_without_silero_only_the_energy_map_is_made_and_a_voice_map_cannot_be_asked_for(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setattr(
        starts_module, "read_audio", lambda *a, **k: a[4].write_bytes(_pcm((1.0, 20), (1.0, 8000), (3.0, 20)))
    )
    work = _work(tmp_path)
    starts_runner(Path("ffmpeg"))(work, None)
    assert work.reference is not None
    assert work.reference.is_file()
    assert sorted(path.name for path in tmp_path.glob("**/*.map")) == ["speech.map"]
    with pytest.raises(ValueError, match="Silero"):
        starts_runner(Path("ffmpeg"))(replace(work, speech=tmp_path / "voice.map"), None)
