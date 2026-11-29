"""The sync step: an engine moves a paired subtitle onto its reference, and the same checks follow whichever engine it
was. A subtitle already in time with the reference is kept as it is; a result the engine or its score doubts, or one
that does not lie on the speech, is marked for review. What the step found is kept beside its result, so a resumed job
and the views read it without running anything.
"""

from __future__ import annotations

import json
import shutil
import tempfile
import threading
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from itertools import accumulate
from pathlib import Path

from showrunner.core.cue import Cue, read_cues, write_cues
from showrunner.stages.subtitles.options import KEEP, SOUNDS
from showrunner.stages.subtitles.sounds import without_sounds
from showrunner.stages.subtitles.starts import FRAME
from showrunner.stages.subtitles.work import Runner, StepWork
from showrunner.tools.sync import (
    IN_SYNC_BELOW,
    UNSURE_BELOW,
    Setting,
    SettingKind,
    SyncAdapter,
    SyncError,
    SyncOutcome,
    SyncRequest,
)

# Raised when the same files and settings give another result or report, so a sync kept from before runs again.
REVISION = 2
# The setting every engine has besides its two thresholds: how far a stretch may lie off the speech, in seconds.
OFF_SPEECH_BEYOND = "off_speech_beyond"
OFF_SPEECH = 1.0
# Measured on real files: stretches of 2 minutes, searched 4 s each way. A result lies off the speech where two or more
# stretches do, since one stretch read off by its music or laugh track is common in a right result.
STRETCH, SEARCH, _STEP = 120.0, 4.0, 0.05
_OFF_STRETCHES = 2
_FEWEST = 3.0  # seconds of subtitle a stretch needs to be read at all
_REPORT = ".sync.json"


@dataclass(frozen=True, slots=True)
class SyncReport:
    """What a sync step found in one subtitle."""

    engine: str
    offset: float  # seconds the engine moved the subtitle by; negative is earlier
    scale: float  # the stretch applied before the offset; 1 is none
    score: float  # the engine's confidence, see `SyncOutcome.score`
    shift: float  # the largest distance any line was moved by
    in_sync: bool  # the subtitle was already in time, so it was kept as it is
    needs_review: bool  # the engine or the score doubts the result, or it lies off the speech
    # Where the result lies off the speech: each stretch by its start and the shift that would lay it on the speech, in
    # seconds. Empty where it lies on it or was not checked.
    off_speech: tuple[tuple[float, float], ...] = ()


def speech_settings() -> list[Setting]:
    """The setting of the speech check, which the results of every engine get."""
    return [Setting(OFF_SPEECH_BEYOND, SettingKind.NUMBER, str(OFF_SPEECH))]


def thresholds(adapter: SyncAdapter, settings: Mapping[str, str]) -> tuple[float, float]:
    """The shift below which a subtitle counts as in sync and the score below which a result needs review: the place's
    values, the engine's own where a place sets none or one that is no number. An engine that gives no score has no
    score threshold, so only its own doubt marks a result."""
    unsure_below = adapter.defaults.get(UNSURE_BELOW)
    return (
        _number(settings.get(IN_SYNC_BELOW), float(adapter.defaults[IN_SYNC_BELOW])),
        0.0 if unsure_below is None else _number(settings.get(UNSURE_BELOW), float(unsure_below)),
    )


def judge(
    adapter: SyncAdapter,
    outcome: SyncOutcome,
    settings: Mapping[str, str],
    off: Sequence[tuple[float, float]] = (),
) -> SyncReport:
    """The checks on what an engine found, against the thresholds of the place; `off` are the stretches of its result
    that lie off the speech."""
    in_sync_below, unsure_below = thresholds(adapter, settings)
    off_speech = tuple(off) if len(off) >= _OFF_STRETCHES else ()
    return SyncReport(
        adapter.name,
        outcome.offset,
        outcome.scale,
        outcome.score,
        outcome.shift,
        in_sync=outcome.shift < in_sync_below,
        needs_review=outcome.unsure or outcome.score < unsure_below or bool(off_speech),
        off_speech=off_speech,
    )


def off_speech(cues: Sequence[Cue], speech: bytes, beyond: float = OFF_SPEECH) -> list[tuple[float, float]]:
    """The stretches of `STRETCH` seconds where the cues lie off the speech map by more than `beyond`, each with its
    start and the shift within `SEARCH` that best lays its cues on the speech: the shift at which most frames agree,
    shown and speech or neither. A stretch with too little subtitle to tell is passed over."""
    total, size = len(speech), round(STRETCH / FRAME)
    heard = [0, *accumulate(speech)]
    reach, step = round(SEARCH / FRAME), round(_STEP / FRAME)
    frames = [(round(cue.start / FRAME), round(cue.end / FRAME)) for cue in cues]

    def spoken(first: int, last: int) -> int:
        first, last = min(max(first, 0), total), min(max(last, 0), total)
        return heard[last] - heard[first] if first < last else 0

    found = []
    for begin in range(0, total, size):
        end = begin + size
        spans = [(max(first, begin), min(last, end)) for first, last in frames if first < end and last > begin]
        if sum(last - first for first, last in spans) < _FEWEST / FRAME:
            continue
        # The frames that agree, less what is the same at every shift: twice the speech under the cues, less the
        # speech in the stretch.
        best = max(
            range(-reach, reach + 1, step),
            key=lambda at: (
                2 * sum(spoken(first + at, last + at) for first, last in spans) - spoken(begin + at, end + at)
            ),
        )
        if abs(best * FRAME) > beyond:
            found.append((round(begin * FRAME, 2), round(best * FRAME, 2)))
    return found


def sync_runner(adapters: Mapping[str, SyncAdapter]) -> Runner:
    """The runner of the sync step, taking the engine the step names from `adapters`, by name. A subtitle in sync is
    written as a copy of the one it was given, byte for byte, so the step's result always exists. Unless the step keeps
    them, the engine works against the reference without its sound descriptions."""

    def run(work: StepWork, cancel: threading.Event | None) -> None:
        if work.source is None:
            raise ValueError("syncing needs the subtitle it works on")
        adapter = adapters.get(work.step.engine.value)
        if adapter is None:
            raise SyncError(f"{work.step.engine.value} cannot run")
        if work.reference is None and not adapter.audio:
            raise SyncError(f"{adapter.name} needs a program to work against the audio")
        settings = dict(work.step.settings)
        keep_sounds = settings.pop(SOUNDS, "") == KEEP
        beyond = _number(settings.pop(OFF_SPEECH_BEYOND, None), OFF_SPEECH)
        with tempfile.TemporaryDirectory(dir=work.output.parent, ignore_cleanup_errors=True) as scratch:
            reference = work.reference
            if reference is not None and not keep_sounds:
                cues = read_cues(reference, work.reference_language)
                if len(spoken := without_sounds(cues)) < len(cues):
                    reference = Path(scratch) / reference.name
                    write_cues(reference, spoken, language=work.reference_language)
            outcome = adapter.sync(
                SyncRequest(
                    work.source,
                    work.video,
                    reference,
                    work.output,
                    settings,
                    work.language,
                    progress=work.progress,
                    cancel=cancel,
                )
            )
        if outcome.shift < thresholds(adapter, settings)[0]:
            shutil.copyfile(work.source, work.output)
        off: list[tuple[float, float]] = []
        if work.speech is not None and work.speech.is_file():
            off = off_speech(read_cues(work.output, work.language), work.speech.read_bytes(), beyond)
        report = judge(adapter, outcome, settings, off)
        _report_path(work.output).write_text(json.dumps(asdict(report)), encoding="utf-8")

    return run


def read_report(output: Path) -> SyncReport | None:
    """What the sync step that wrote `output` found; None when it has not run or its report is lost."""
    try:
        found = json.loads(_report_path(output).read_text(encoding="utf-8"))
        found["off_speech"] = tuple((float(start), float(shift)) for start, shift in found.get("off_speech", ()))
        return SyncReport(**found)
    except (OSError, ValueError, TypeError, AttributeError):
        return None


def _report_path(output: Path) -> Path:
    return output.with_name(output.name + _REPORT)


def _number(text: str | None, default: float) -> float:
    try:
        value = float(text) if text else default
    except ValueError:
        return default
    return value if value >= 0 else default
