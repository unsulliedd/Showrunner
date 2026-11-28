"""The reference's starts lined up with the speech: a cue that comes up in silence, as a disc's chained cues do after a
pause, waits for its speech. Its end stays, so the reference keeps its lines and reading time.

The speech comes from one audio track, read once per video into a speech map: one mark per 10 ms frame, speech or not,
by the frame's energy over the track's own noise floor. Measured against WebRTC's voice detector on three episodes, the
two found the same onsets to a frame; the energy needs no library.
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
from showrunner.stages.subtitles.options import AS_THEY_ARE, LONGEST_MOVE, STARTS
from showrunner.stages.subtitles.plan import AUDIO, CHANNELS
from showrunner.stages.subtitles.work import Runner, StepWork
from showrunner.tools.ffmpeg.audio import SAMPLE_RATE, read_audio
from showrunner.tools.sync import Setting, SettingKind

# Raised when the speech map is made another way, so maps kept from before are made again.
REVISION = 1
# Raised when the move is made another way, so references moved before are moved again; the maps stay.
MOVE_REVISION = 2
FRAME = 0.01  # seconds a mark of the speech map stands for
_SAMPLES = round(SAMPLE_RATE * FRAME)
# Measured on real files: a frame is speech 15 dB over the floor, the level 10 % of the sounding frames stay under; a
# run of speech shorter than 30 ms is a click. Frames of digital silence (under 1 dB) are no part of the floor.
_OVER_FLOOR = 15.0
_FLOOR_SHARE = 0.10
_SHORTEST_RUN = 3
# A cue opens in silence where its speech is in none of the 0.25 s before it and the first 0.1 s of it.
_BEFORE, _AFTER = 0.25, 0.1
# A cue chained to the line before (which ends within 0.25 s of its start) may open on that line's last sound: where
# the sound ends within 0.2 s of its start and 0.25 s or more of silence follows, its own voice is the one after.
# A sound that began less than 0.1 s before the start is taken for the cue's own voice, come a little early.
_TAIL, _PAUSE, _OWN = 0.2, 0.25, 0.1
LEAD = 0.1  # a subtitle reads best when it comes up just before the voice
SHORTEST = 0.7  # the least a moved cue stays on screen
LONGEST = 1.5
_REPORT = ".starts.json"


def starts_settings() -> list[tuple[str, Setting]]:
    """The settings of the Reference row under their keys."""
    return [
        (STARTS, Setting(STARTS, SettingKind.CHOICE, "", (AS_THEY_ARE,))),
        (LONGEST_MOVE, Setting(LONGEST_MOVE, SettingKind.NUMBER, str(LONGEST))),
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
    marks = bytearray(level > threshold for level in levels)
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


def move_starts(cues: Sequence[Cue], speech: bytes, longest: float = LONGEST) -> list[Cue]:
    """The cues with the starts of the ones that open in silence, or on the last sound of the line before they are
    chained to, moved to their own first speech within `longest`, less the lead. A cue keeps `SHORTEST` on screen, so
    a short one moves only as far as that allows, and its end stays."""
    moved = []
    for index, cue in enumerate(cues):
        start = cue.start
        if not _speech_in(speech, cue.start - _BEFORE, cue.start + _AFTER):
            heard = _first_speech(speech, cue.start, cue.start + longest)
        elif index and cues[index - 1].end >= cue.start - _BEFORE:
            heard = _after_tail(speech, cue.start, longest)
        else:
            heard = None
        if heard is not None:
            start = max(cue.start, min(heard - LEAD, cue.end - SHORTEST))
        moved.append(replace(cue, start=start) if start > cue.start else cue)
    return moved


def starts_runner(ffmpeg: Path) -> Runner:
    """The runner of the starts step: the reference (`source`) moved against the speech map (`reference`), which is
    read from the video's audio first where it is not there yet. What the step did is kept beside its result."""

    def run(work: StepWork, cancel: threading.Event | None) -> None:
        if work.source is None or work.reference is None:
            raise ValueError("moving the starts needs the reference and the place of its speech map")
        settings = dict(work.step.settings)
        if not work.reference.is_file():
            work.reference.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=work.reference.parent, ignore_cleanup_errors=True) as scratch:
                pcm = Path(scratch) / "audio.pcm"
                read_audio(
                    ffmpeg, work.video, int(settings[AUDIO]), int(settings.get(CHANNELS) or 0), pcm, cancel=cancel
                )
                found = speech_map(pcm.read_bytes())
            work.reference.write_bytes(found)
        cues = read_cues(work.source, work.language)
        moved = move_starts(cues, work.reference.read_bytes(), _longest(settings.get(LONGEST_MOVE, "")))
        write_cues(work.output, moved, language=work.language)
        shifts = [after.start - before.start for before, after in zip(cues, moved, strict=True) if after is not before]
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
