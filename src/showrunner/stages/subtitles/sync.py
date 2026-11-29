"""The sync step: an engine moves a paired subtitle onto its reference, and the same checks follow whichever engine it
was. A subtitle already in time with the reference is kept as it is; a result the engine or its score doubts, or one
that does not lie on the speech, is marked for review. What the engine found is kept beside the step's result as it
came, with the engine's moved subtitle, and judged when it is read: the thresholds only judge, so a changed one judges
the kept result again and the engine does not run.
"""

from __future__ import annotations

import json
import shutil
import tempfile
import threading
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from itertools import accumulate
from pathlib import Path

from showrunner.core.cue import Cue, read_cues, write_cues
from showrunner.stages.subtitles.options import KEEP, SOUNDS
from showrunner.stages.subtitles.plan import Step, StepKind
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
REVISION = 3
# The setting every engine has besides its two thresholds: how far a stretch may lie off the speech, in seconds.
OFF_SPEECH_BEYOND = "off_speech_beyond"
OFF_SPEECH = 1.0
# The settings that only judge what the engine found; a result is kept apart from them.
JUDGED = frozenset({IN_SYNC_BELOW, UNSURE_BELOW, OFF_SPEECH_BEYOND})
# Measured on real files: stretches of 2 minutes, searched 4 s each way. A result lies off the speech where two or more
# stretches do, since one stretch read off by its music or laugh track is common in a right result.
STRETCH, SEARCH, _STEP = 120.0, 4.0, 0.05
_OFF_STRETCHES = 2
_FEWEST = 3.0  # seconds of subtitle a stretch needs to be read at all
_REPORT = ".sync.json"
_MOVED = ".moved"

type Stretches = tuple[tuple[float, float], ...]


@dataclass(frozen=True, slots=True)
class SyncFound:
    """What the engine found in one subtitle, as it came: judged against the place's thresholds when it is read."""

    engine: str
    offset: float  # seconds the engine moved the subtitle by; negative is earlier
    scale: float  # the stretch applied before the offset; 1 is none
    score: float  # the engine's confidence, see `SyncOutcome.score`
    unsure: bool  # the engine's own doubt
    length: float  # seconds from the start of the file to the end of the subtitle's last line
    defaults: Mapping[str, str]  # the engine's own thresholds
    # Every stretch read on the speech map, by its start and the shift that would lay it on the speech, in seconds: of
    # the engine's result and of the subtitle as it was. Empty where no map was read.
    moved: Stretches = ()
    kept: Stretches = ()
    # The user took the result as it is; the engine running again writes another result, which drops it.
    accepted: bool = False

    @property
    def shift(self) -> float:
        return SyncOutcome(self.offset, self.scale, length=self.length).shift


@dataclass(frozen=True, slots=True)
class SyncReport:
    """What a sync step found in one subtitle, judged against the place's thresholds."""

    engine: str
    offset: float
    scale: float
    score: float
    shift: float  # the largest distance any line was moved by
    in_sync: bool  # the subtitle was already in time, so it is kept as it is
    needs_review: bool  # the engine or the score doubts the result, or it lies off the speech
    # Where the result lies off the speech: each stretch by its start and the shift that would lay it on the speech, in
    # seconds. Empty where it lies on it or was not checked.
    off_speech: Stretches = ()
    accepted: bool = False

    @property
    def needs_look(self) -> bool:
        """Needs review and not accepted, so the file waits for the user."""
        return self.needs_review and not self.accepted


def speech_settings() -> list[Setting]:
    """The setting of the speech check, which the results of every engine get."""
    return [Setting(OFF_SPEECH_BEYOND, SettingKind.NUMBER, str(OFF_SPEECH))]


def engine_step(step: Step) -> Step:
    """The step as the engine sees it: a sync without the settings that only judge its result, so a result is kept by
    what makes it."""
    if step.kind is not StepKind.SYNC:
        return step
    return replace(step, settings=tuple((key, value) for key, value in step.settings if key not in JUDGED))


def thresholds(defaults: Mapping[str, str], settings: Mapping[str, str]) -> tuple[float, float]:
    """The shift below which a subtitle counts as in sync and the score below which a result needs review: the place's
    values, the engine's own `defaults` where a place sets none or one that is no number. An engine that gives no score
    has no score threshold, so only its own doubt marks a result."""
    unsure_below = defaults.get(UNSURE_BELOW)
    return (
        _number(settings.get(IN_SYNC_BELOW), float(defaults[IN_SYNC_BELOW])),
        0.0 if unsure_below is None else _number(settings.get(UNSURE_BELOW), float(unsure_below)),
    )


def judge(found: SyncFound, settings: Mapping[str, str]) -> SyncReport:
    """The checks on what an engine found, against the thresholds of the place. A subtitle in sync is checked on the
    speech as it was, since that is what the step keeps."""
    in_sync_below, unsure_below = thresholds(found.defaults, settings)
    beyond = _number(settings.get(OFF_SPEECH_BEYOND), OFF_SPEECH)
    in_sync = found.shift < in_sync_below
    off = tuple(stretch for stretch in (found.kept if in_sync else found.moved) if abs(stretch[1]) > beyond)
    off = off if len(off) >= _OFF_STRETCHES else ()
    return SyncReport(
        found.engine,
        found.offset,
        found.scale,
        found.score,
        found.shift,
        in_sync=in_sync,
        needs_review=found.unsure or found.score < unsure_below or bool(off),
        off_speech=off,
        accepted=found.accepted,
    )


def stretches(cues: Sequence[Cue], speech: bytes) -> Stretches:
    """The stretches of `STRETCH` seconds of the cues, each with its start and the shift within `SEARCH` that best lays
    its cues on the speech map: the shift at which most frames agree, shown and speech or neither. A stretch with too
    little subtitle to tell is passed over."""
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
        found.append((round(begin * FRAME, 2), round(best * FRAME, 2)))
    return tuple(found)


def sync_runner(adapters: Mapping[str, SyncAdapter]) -> Runner:
    """The runner of the sync step, taking the engine the step names from `adapters`, by name. The engine's result is
    kept beside the step's, and the step's result is that, or a byte copy of the subtitle it was given where it is in
    sync, so it always exists. Unless the step keeps them, the engine works against the reference without its sound
    descriptions."""

    def run(work: StepWork, cancel: threading.Event | None) -> None:
        if work.source is None:
            raise ValueError("syncing needs the subtitle it works on")
        adapter = adapters.get(work.step.engine.value)
        if adapter is None:
            raise SyncError(f"{work.step.engine.value} cannot run")
        if work.reference is None and not adapter.audio:
            raise SyncError(f"{adapter.name} needs a program to work against the audio")
        settings = {key: value for key, value in work.step.settings if key not in JUDGED}
        keep_sounds = settings.pop(SOUNDS, "") == KEEP
        moved = _moved_path(work.output)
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
                    moved,
                    settings,
                    work.language,
                    progress=work.progress,
                    cancel=cancel,
                )
            )
        read: tuple[Stretches, Stretches] = ((), ())
        if work.speech is not None and work.speech.is_file():
            speech = work.speech.read_bytes()
            read = (
                stretches(read_cues(moved, work.language), speech),
                stretches(read_cues(work.source, work.language), speech),
            )
        found = SyncFound(
            adapter.name,
            outcome.offset,
            outcome.scale,
            outcome.score,
            outcome.unsure,
            outcome.length,
            {key: value for key, value in adapter.defaults.items() if key in JUDGED},
            *read,
        )
        _write(work.output, found)
        settle(work.output, work.source, dict(work.step.settings))

    return run


def settle(output: Path, source: Path, settings: Mapping[str, str]) -> None:
    """Make the step's result what the place's thresholds judge it: the subtitle as it was where it is in sync, the
    engine's result otherwise. Written only where it changes, since the steps after it run again on a new file."""
    found = _read(output)
    moved = _moved_path(output)
    if found is None or not moved.is_file():
        return
    wanted = source if judge(found, settings).in_sync else moved
    if not output.is_file() or wanted.read_bytes() != output.read_bytes():
        shutil.copyfile(wanted, output)


def read_report(output: Path, settings: Mapping[str, str] | None = None) -> SyncReport | None:
    """What the sync step that wrote `output` found, judged against `settings`; None when it has not run or its report
    is lost."""
    found = _read(output)
    return judge(found, settings or {}) if found is not None else None


def accept(output: Path) -> bool:
    """Take the result of the sync step that wrote `output` as it is; False where it has not run."""
    found = _read(output)
    if found is None:
        return False
    _write(output, replace(found, accepted=True))
    return True


def _read(output: Path) -> SyncFound | None:
    try:
        found = json.loads(_report_path(output).read_text(encoding="utf-8"))
        for name in ("moved", "kept"):
            found[name] = tuple((float(start), float(shift)) for start, shift in found.get(name, ()))
        return SyncFound(**found)
    except (OSError, ValueError, TypeError, AttributeError):
        return None


def _write(output: Path, found: SyncFound) -> None:
    _report_path(output).write_text(json.dumps(asdict(found)), encoding="utf-8")


def _report_path(output: Path) -> Path:
    return output.with_name(output.name + _REPORT)


def _moved_path(output: Path) -> Path:
    return output.with_name(output.stem + _MOVED + output.suffix)


def _number(text: str | None, default: float) -> float:
    try:
        value = float(text) if text else default
    except ValueError:
        return default
    return value if value >= 0 else default
