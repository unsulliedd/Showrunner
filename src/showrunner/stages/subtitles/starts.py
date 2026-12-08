"""The reference's starts lined up with the speech: a cue that comes up in silence, as a disc's chained cues do after a
pause, waits for its speech. Its end stays, so the reference keeps its lines and reading time, but for a cue whose
voice begins too near its end to keep it on screen: a disc's cues can come up early as a block, end and all, and such
a cue moves whole.

The speech comes from one audio track, read once per video into a speech map: one mark per 10 ms frame, speech or not,
by the frame's energy over the track's own noise floor. Measured against WebRTC's voice detector on three episodes, the
two found the same onsets to a frame; the energy needs no library.

Where Silero voice detection is installed, the same read also makes a voice map: the same marks, from a model that
tells voices from music and effects. On live action the energy calls the score and the effects speech, so the holes of
a sync and its check on the speech read the voice map, on any track; the starts stay on the energy map, which they were
measured on.
"""

from __future__ import annotations

import json
import math
import statistics
import tempfile
import threading
from array import array
from collections.abc import Sequence
from dataclasses import asdict, dataclass, replace
from operator import mul
from pathlib import Path

from showrunner.core.cue import Cue, read_cues, write_cues
from showrunner.stages.subtitles.options import AS_THEY_ARE, KEEP, LONGEST_MOVE, SOUNDS, STARTS, TEXT
from showrunner.stages.subtitles.plan import AUDIO, CHANNELS
from showrunner.stages.subtitles.sounds import sound_only
from showrunner.stages.subtitles.work import Runner, StepWork
from showrunner.tools.ffmpeg.audio import SAMPLE_RATE, read_audio
from showrunner.tools.silero import WINDOW, SileroVad
from showrunner.tools.sync import Setting, SettingKind

# Raised when the speech map is made another way, so maps kept from before are made again.
REVISION = 1
# Raised when the voice map is made another way; a new model makes new maps by its own digest.
VOICE_REVISION = 1
# Raised when the move is made another way, so references moved before are moved again; the maps stay.
MOVE_REVISION = 3
FRAME = 0.01  # seconds a mark of the speech map stands for
_SAMPLES = round(SAMPLE_RATE * FRAME)
# Measured on real files: a frame is speech 15 dB over the floor, the level 10 % of the sounding frames stay under; a
# run of speech shorter than 30 ms is a click. Frames of digital silence (under 1 dB) are no part of the floor.
_OVER_FLOOR = 15.0
_FLOOR_SHARE = 0.10
_SHORTEST_RUN = 3
# As Silero's own speech finder: speech from a window scored 0.5, lasting until one under 0.35.
_VOICE_ON, _VOICE_OFF = 0.5, 0.35
# A cue opens in silence where its speech is in none of the 0.25 s before it and the first 0.1 s of it.
_BEFORE, _AFTER = 0.25, 0.1
# A cue chained to the line before (which ends within 0.25 s of its start) may open on that line's last sound: where
# the sound ends within 0.2 s of its start and 0.25 s or more of silence follows, its own voice is the one after.
# A sound that began less than 0.1 s before the start is taken for the cue's own voice, come a little early.
_TAIL, _PAUSE, _OWN = 0.2, 0.25, 0.1
LEAD = 0.1  # a subtitle reads best when it comes up just before the voice
SHORTEST = 0.7  # the least a moved cue stays on screen
# Measured on real files: a voice 1.5 to 2 s into a cue that opens in silence is still its own.
LONGEST = 2.0
GAP = 0.12  # what a cue moved whole leaves before the next, as a disc's chained cues do
_REPORT = ".starts.json"


def starts_settings() -> list[tuple[str, Setting]]:
    """The settings of the Reference row under their keys."""
    return [
        (STARTS, Setting(STARTS, SettingKind.CHOICE, "", (AS_THEY_ARE,))),
        (LONGEST_MOVE, Setting(LONGEST_MOVE, SettingKind.NUMBER, str(LONGEST))),
        (SOUNDS, Setting(SOUNDS, SettingKind.CHOICE, "", (KEEP,))),
        (TEXT, Setting(TEXT, SettingKind.CHOICE, "", (KEEP,))),
    ]


@dataclass(frozen=True, slots=True)
class StartsReport:
    moved: int  # the cues whose start moved
    median: float  # seconds the moved starts moved by, at the median; 0 where none moved


def speech_map(pcm: bytes) -> bytes:
    """One byte per frame of 16 kHz mono 16-bit samples, 1 where it is speech.

    shortcut: the samples are held whole, about 115 MB an hour twice over while they are read; read them in parts if
    a long film strains the memory."""
    samples = array("h")
    samples.frombytes(pcm[: len(pcm) - len(pcm) % 2])
    count = len(samples) // _SAMPLES
    levels = []
    for index in range(count):
        frame = samples[index * _SAMPLES : (index + 1) * _SAMPLES]
        levels.append(10 * math.log10(sum(map(mul, frame, frame)) / _SAMPLES + 1))
    sounding = sorted(level for level in levels if level > 1)
    if not sounding:
        return bytes(count)
    threshold = sounding[int(len(sounding) * _FLOOR_SHARE)] + _OVER_FLOOR
    return _without_clicks(bytearray(level > threshold for level in levels))


def voice_map(chances: Sequence[float], frames: int) -> bytes:
    """The map of `frames` frames from Silero's chance of speech in each window of the same samples: one byte per
    frame, 1 where it is speech. A frame takes the window its middle lies in."""
    voiced = []
    on = False
    for chance in chances:
        on = chance >= (_VOICE_OFF if on else _VOICE_ON)
        voiced.append(on)
    marks = bytearray(frames)
    for index in range(frames):
        window = (index * _SAMPLES + _SAMPLES // 2) // WINDOW
        marks[index] = window < len(voiced) and voiced[window]
    return _without_clicks(marks)


def _without_clicks(marks: bytearray) -> bytes:
    """`marks` without the runs of speech too short to be a voice."""
    count = len(marks)
    start = None
    for index in range(count + 1):
        on = index < count and marks[index]
        if on and start is None:
            start = index
        elif not on and start is not None:
            if index - start < _SHORTEST_RUN:
                marks[start:index] = bytes(index - start)
            start = None
    return bytes(marks)


def _speech_in(speech: bytes, start: float, end: float) -> bool:
    first, last = max(0, round(start / FRAME)), min(len(speech), round(end / FRAME))
    return first < last and any(speech[first:last])


def _first_speech(speech: bytes, start: float, end: float) -> float | None:
    first, last = max(0, round(start / FRAME)), min(len(speech), round(end / FRAME))
    found = speech.find(1, first, last) if first < last else -1
    return None if found < 0 else found * FRAME


def _after_tail(speech: bytes, start: float, longest: float) -> float | None:
    """Where a chained cue's own voice begins after the last sound of the line before, within `longest`; None where
    the sound at its start may be its own: a voice that begins at the start, one that runs on, or no pause after."""
    at = round(start / FRAME)
    if not 0 < at < len(speech) or not any(speech[max(0, at - round(_BEFORE / FRAME)) : at]):
        return None
    if speech[at] and at - (speech.rfind(0, 0, at) + 1) < round(_OWN / FRAME):
        return None
    ends = speech.find(0, at)
    if ends < 0 or ends - at > round(_TAIL / FRAME):
        return None
    voice = speech.find(1, ends, round((start + longest) / FRAME))
    return voice * FRAME if voice >= 0 and voice - ends >= round(_PAUSE / FRAME) else None


def move_starts(cues: Sequence[Cue], speech: bytes, longest: float = LONGEST, keep_sounds: bool = False) -> list[Cue]:
    """The cues with the starts of the ones that open in silence, or on the last sound of the line before they are
    chained to, moved to their own first speech within `longest`, less the lead. A cue keeps `SHORTEST` on screen: one
    whose voice begins later than that allows moves whole, its end too, as far as the next cue leaves room, and
    otherwise only as far as `SHORTEST` allows. Unless `keep_sounds`, the next cue is the next that holds words, and a
    sound description a cue moved whole runs into starts after it, or is left out where nothing of it is left."""
    moved = _moves(cues, speech, longest, keep_sounds)
    return moved if keep_sounds else _after_moved(cues, moved)


def _moves(cues: Sequence[Cue], speech: bytes, longest: float, keep_sounds: bool) -> list[Cue]:
    """`move_starts` but for the sound descriptions in the way: one cue for each cue, each moved or as it was."""
    moved = []
    for index, cue in enumerate(cues):
        start = cue.start
        if not _speech_in(speech, cue.start - _BEFORE, cue.start + _AFTER):
            heard = _first_speech(speech, cue.start, cue.start + longest)
        elif index and cues[index - 1].end >= cue.start - _BEFORE:
            heard = _after_tail(speech, cue.start, longest)
        else:
            heard = None
        if heard is not None and (wanted := heard - LEAD) > cue.start:
            if wanted <= cue.end - SHORTEST:
                start = wanted
            else:
                room = _next_start(cues, index, keep_sounds) - GAP - cue.end
                shift = min(wanted - cue.start, room)
                if shift > max(0.0, cue.end - SHORTEST - cue.start):
                    moved.append(replace(cue, start=cue.start + shift, end=cue.end + shift))
                    continue
                start = max(cue.start, cue.end - SHORTEST)
        moved.append(replace(cue, start=start) if start > cue.start else cue)
    return moved


def _next_start(cues: Sequence[Cue], index: int, keep_sounds: bool) -> float:
    later = (cue for cue in cues[index + 1 :] if keep_sounds or not sound_only(cue.text))
    return next((cue.start for cue in later), math.inf)


def _after_moved(cues: Sequence[Cue], placed: Sequence[Cue]) -> list[Cue]:
    """`placed` with the sound descriptions that a cue moved whole runs into started after it; one with no time left
    is dropped. A sound description that overlapped a line before anything moved stays as it was."""
    found: list[Cue] = []
    end = -math.inf  # the end of the last cue moved whole
    for before, cue in zip(cues, placed, strict=True):
        if cue.end != before.end:
            end = cue.end
        if not sound_only(cue.text) or cue.start >= end:
            found.append(cue)
        elif cue.end > end:
            found.append(replace(cue, start=end))
    return found


def starts_runner(ffmpeg: Path, silero: SileroVad | None = None) -> Runner:
    """The runner of the starts step: the reference (`source`) moved against the speech map (`reference`), which is
    read from the video's audio first where it is not there yet, with the voice map (`speech`) where the step asks
    for one, from the same read. What the step did is kept beside its result. With no reference to move, for the
    audio as the reference, only the maps are read."""

    def run(work: StepWork, cancel: threading.Event | None) -> None:
        if work.reference is None:
            raise ValueError("the starts step needs the place of its speech map")
        if work.speech is not None and silero is None:
            raise ValueError("a voice map needs Silero voice detection")
        settings = dict(work.step.settings)
        energy, voice = work.reference, work.speech
        if not energy.is_file() or (voice is not None and not voice.is_file()):
            energy.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=energy.parent, ignore_cleanup_errors=True) as scratch:
                pcm = Path(scratch) / "audio.pcm"
                read_audio(
                    ffmpeg, work.video, int(settings[AUDIO]), int(settings.get(CHANNELS) or 0), pcm, cancel=cancel
                )
                samples = pcm.read_bytes()
            found = speech_map(samples)
            if not energy.is_file():
                energy.write_bytes(found)
            if voice is not None and silero is not None and not voice.is_file():
                voice.parent.mkdir(parents=True, exist_ok=True)
                voice.write_bytes(voice_map(silero.probabilities(samples, cancel), len(found)))
        if work.source is None:
            return
        cues = read_cues(work.source, work.language)
        keep_sounds = settings.get(SOUNDS) == KEEP
        placed = _moves(cues, work.reference.read_bytes(), _longest(settings.get(LONGEST_MOVE, "")), keep_sounds)
        write_cues(work.output, placed if keep_sounds else _after_moved(cues, placed), language=work.language)
        shifts = [after.start - before.start for before, after in zip(cues, placed, strict=True) if after is not before]
        report = StartsReport(len(shifts), statistics.median(shifts) if shifts else 0.0)
        _report_path(work.output).write_text(json.dumps(asdict(report)), encoding="utf-8")

    return run


def read_report(output: Path) -> StartsReport | None:
    """What the starts step that wrote `output` did; None when it has not run or its report is lost."""
    try:
        return StartsReport(**json.loads(_report_path(output).read_text(encoding="utf-8")))
    except (OSError, ValueError, TypeError):
        return None


def _report_path(output: Path) -> Path:
    return output.with_name(output.name + _REPORT)


def _longest(text: str) -> float:
    try:
        value = float(text) if text else LONGEST
    except ValueError:
        return LONGEST
    return value if value >= 0 else LONGEST
