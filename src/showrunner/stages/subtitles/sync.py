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
from bisect import bisect_left
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from itertools import accumulate
from math import ceil
from pathlib import Path
from typing import TYPE_CHECKING

from showrunner.core.cue import Cue, read_cues, write_cues
from showrunner.core.language import Language
from showrunner.stages.subtitles.anchors import Anchors, anchors, covers, read_anchors, steady_runs, write_anchors
from showrunner.stages.subtitles.captions import onto_captions
from showrunner.stages.subtitles.options import KEEP, SOUNDS
from showrunner.stages.subtitles.parts import OFF_PAIRS, Laid, joined, lay, off_pairs, onto_voice
from showrunner.stages.subtitles.plan import Step, StepKind, shifts_of
from showrunner.stages.subtitles.shifts import Shift, lay_shifts
from showrunner.stages.subtitles.sounds import sound_only, without_sounds
from showrunner.stages.subtitles.starts import FRAME
from showrunner.stages.subtitles.words import heard_sentences
from showrunner.stages.subtitles.work import Runner, StepWork
from showrunner.tools.meaning import MeaningError, MeaningModel
from showrunner.tools.process import ProcessCancelledError
from showrunner.tools.sync import (
    IN_SYNC_BELOW,
    UNSURE_BELOW,
    Setting,
    SettingKind,
    SyncAdapter,
    SyncError,
    SyncOutcome,
    SyncRequest,
    one_shift,
)

if TYPE_CHECKING:
    import numpy as np

# Raised when the same files and settings give another result or report, so a sync kept from before runs again.
REVISION = 13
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
# A part of the subtitle at least this long, read off the speech as a whole, marks the result alone: a shorter one is
# read but may lie off on a cartoon's continuous talk.
_WHOLE_PART = 60.0
# A hole: speech the reference says nothing over, such as a foreign language a disc does not subtitle. A translation
# may still have lines there, which no engine can match; they are left out of the engine's work and placed after it.
HOLE_SPEECH = 3.5  # seconds of speech between two spoken reference cues that make a hole
_COVER = 0.3  # speech this close to a spoken cue is its own
# Measured on a file cut differently from its reference, in steps of up to 4.6 s, and the same file moved by up to
# 25 s: the whole file is first laid on the speech within a minute, then each stretch within 8 s (4 s misses the
# later steps), and a line is in a hole where its whole span then lies in it but for 1.5 s.
_WHOLE_SEARCH, _PICK_SEARCH, _PICK_MARGIN = 60.0, 8.0, 1.5
_REPORT = ".sync.json"
_ANCHORS = ".anchors.json"
# What became of the meaning anchors, in `SyncFound.meaning`: made (kept beside the result), the language of the
# subtitle or its reference not covered by the model (followed by its code), or the model not opened (followed by why).
MEANING_MADE, MEANING_UNCOVERED, MEANING_FAILED = "made", "uncovered", "failed"
_MOVED = ".moved"

type Stretches = tuple[tuple[float, float, float], ...]  # start, end and shift, in seconds
type Spans = tuple[tuple[float, float], ...]
type Holes = tuple[tuple[float, float], ...]
type Parts = tuple[tuple[float, float, float], ...]  # first and last second in the video, and level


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
    # Every stretch read on the speech map, with the shift that would lay it on the speech, in seconds: of the step's
    # result and of the subtitle as it was. Empty where no map was read.
    moved: Stretches = ()
    kept: Stretches = ()
    # The user took the result as it is; the engine running again writes another result, which drops it.
    accepted: bool = False
    placed: int = 0  # the lines said in a hole, which the engine did not see, placed by the speech
    unchecked: Spans = ()  # the stretches that hold a hole, not read on the speech
    captioned: int = 0  # of `placed`, the lines laid on burned-in captions in place of the speech
    heard: int = 0  # of `placed`, the lines laid on the sentences heard in a hole with no captions
    # The meaning anchors: empty where they were not looked for; see `MEANING_MADE`.
    meaning: str = ""
    stretch: float = 1.0  # the part of `scale` the anchors applied before the engine
    # The parts the subtitle was moved in by the meaning anchors, in place of the engine's result; empty where the
    # engine's result is the step's. `offset` and `scale` stay the engine's.
    parts: Parts = ()
    unplaced: int = 0  # the lines with no room in the video, spread between their neighbours
    largest: float = 0.0  # the largest move of a line, where moved in parts
    one_shift: bool = False  # the anchors showed parts, but the engine was set to one shift
    # Where the meaning anchors are trusted and the engine's result is the step's: each piece of the anchors, and each
    # run of pairs far off inside one, with the shift that would lay it on the pairs; of the step's result and of the
    # subtitle as it was. Empty where not compared, a result in parts among them (it agrees by construction).
    pairs_off: Stretches = ()
    pairs_off_kept: Stretches = ()
    unused: Parts = ()  # the parts the anchors showed and the step did not act on: one shift, or worse on the speech
    # Of a shift step: the stretches the user shifted, and what the sync's own result read on the speech before.
    shifted: int = 0
    before: Stretches = ()

    @property
    def shift(self) -> float:
        if self.parts:
            return self.largest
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
    # Where the result lies off the speech: each stretch and the shift that would lay it on the speech, in seconds.
    # Empty where it lies on it or was not checked.
    off_speech: Stretches = ()
    accepted: bool = False
    placed: int = 0  # the lines placed by the speech in the step's result; none where the subtitle is kept as it was
    unchecked: Spans = ()  # the stretches not checked on the speech, for holding a hole
    captioned: int = 0  # as `SyncFound.captioned`; none where the subtitle is kept as it was
    heard: int = 0  # as `SyncFound.heard`; none where the subtitle is kept as it was
    meaning: str = ""  # as `SyncFound.meaning`
    stretch: float = 1.0
    parts: Parts = ()  # as `SyncFound.parts`; none where the subtitle is kept as it was
    unplaced: int = 0
    one_shift: bool = False
    off_pairs: Stretches = ()  # the pieces lying off the meaning pairs; none where not compared
    unused: Parts = ()
    # The engine doubted its result, but the meaning pairs agree with it, so it is not marked.
    doubt_set_aside: bool = False
    shifted: int = 0  # as `SyncFound.shifted`
    # Every stretch read on the speech and every piece compared with the pairs, however little it is off.
    read_speech: Stretches = ()
    read_pairs: Stretches = ()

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
    parts = () if in_sync else found.parts
    read = found.kept if in_sync else found.moved
    off = tuple(stretch for stretch in read if abs(stretch[2]) > beyond)
    # One stretch off is common in a right result, unless it is a whole part by itself, or is what is left of several
    # after the user shifted the others.
    whole = {(start, end) for start, end, _ in parts if end - start >= _WHOLE_PART}
    several = max(len(off), sum(abs(shift) > beyond for *_, shift in found.before)) >= _OFF_STRETCHES
    off = off if several or any((start, end) in whole for start, end, _ in off) else ()
    unplaced = 0 if in_sync else found.unplaced
    # The meaning pairs judge the engine's result where they were compared with it, in place of the engine's own doubt;
    # a result in parts is neither's.
    compared = () if parts else found.pairs_off_kept if in_sync else found.pairs_off
    pairs = tuple(stretch for stretch in compared if abs(stretch[2]) > OFF_PAIRS)
    doubt = not parts and (found.unsure or found.score < unsure_below)
    # A reference with next to no lines makes the whole file a hole, which would leave any move unchecked.
    unread = not in_sync and bool(found.unchecked) and not found.moved
    return SyncReport(
        found.engine,
        found.offset,
        found.scale,
        found.score,
        found.shift,
        in_sync=in_sync,
        needs_review=(doubt and not compared) or bool(off) or bool(pairs) or bool(unplaced) or unread,
        off_speech=off,
        accepted=found.accepted,
        placed=0 if in_sync else found.placed,
        unchecked=found.unchecked,
        captioned=0 if in_sync else found.captioned,
        heard=0 if in_sync else found.heard,
        meaning=found.meaning,
        stretch=found.stretch,
        parts=parts,
        unplaced=unplaced,
        one_shift=found.one_shift,
        off_pairs=pairs,
        unused=found.unused,
        doubt_set_aside=doubt and bool(compared) and not pairs,
        shifted=found.shifted,
        read_speech=read,
        read_pairs=compared,
    )


def stretches(
    cues: Sequence[Cue],
    speech: bytes,
    holes: Holes = (),
    *,
    length: float = STRETCH,
    search: float = SEARCH,
    spans: Spans | None = None,
) -> Stretches:
    """The stretches of the cues, each with the shift within `search` that best lays its cues on the speech map: the
    shift at which most frames agree, shown and speech or neither. The stretches are `spans` where given, else the
    file in stretches of `length` seconds. A stretch with too little subtitle to tell is passed over, and so is one
    that holds a hole, whose speech no reference cue says."""
    total, size = len(speech), round(length / FRAME)
    heard = [0, *accumulate(speech)]
    reach, step = round(search / FRAME), round(_STEP / FRAME)
    frames = [(round(cue.start / FRAME), round(cue.end / FRAME)) for cue in cues]
    if spans is None:
        passed = set(held(holes, length))
        spans = tuple(
            span
            for begin in range(0, total, size)
            if (span := (round(begin * FRAME, 2), round((begin + size) * FRAME, 2))) not in passed
        )
    else:
        spans = tuple(span for span in spans if not _holds(holes, span))

    def spoken(first: int, last: int) -> int:
        first, last = min(max(first, 0), total), min(max(last, 0), total)
        return heard[last] - heard[first] if first < last else 0

    found = []
    for start, finish in spans:
        begin, end = round(start / FRAME), round(finish / FRAME)
        within = [(max(first, begin), min(last, end)) for first, last in frames if first < end and last > begin]
        if sum(last - first for first, last in within) < _FEWEST / FRAME:
            continue
        # The frames that agree, less what is the same at every shift: twice the speech under the cues, less the
        # speech in the stretch.
        best = max(
            range(-reach, reach + 1, step),
            key=lambda at: (
                2 * sum(spoken(first + at, last + at) for first, last in within) - spoken(begin + at, end + at)
            ),
        )
        found.append((start, finish, round(best * FRAME, 2)))
    return tuple(found)


def held(holes: Holes, length: float = STRETCH) -> Spans:
    """The stretches of `length` seconds that hold a hole."""
    return tuple(
        (round(at * length, 2), round((at + 1) * length, 2))
        for at in sorted({at for start, end in holes for at in range(int(start // length), ceil(end / length))})
    )


def windows(parts: Parts) -> Spans:
    """The stretches a result moved in `parts` is read in: each part in stretches of equal length, at most `STRETCH`,
    so none reads across a cut."""
    found: list[tuple[float, float]] = []
    for start, end, _ in parts:
        count = max(1, ceil((end - start) / STRETCH))
        size = (end - start) / count
        found += [(round(start + k * size, 2), round(start + (k + 1) * size, 2)) for k in range(count)]
    return tuple(found)


def _holds(holes: Holes, span: tuple[float, float]) -> bool:
    return any(start < span[1] and end > span[0] for start, end in holes)


def holes(reference: Sequence[Cue], speech: bytes) -> Holes:
    """Where the speech map has `HOLE_SPEECH` seconds of speech or more between two spoken cues of the reference, each
    from its first speech to its last; sound descriptions say no words, so they do not count."""
    total = len(speech)
    spans = sorted(
        (max(0, round((cue.start - _COVER) / FRAME)), round((cue.end + _COVER) / FRAME))
        for cue in reference
        if not sound_only(cue.text)
    )
    found = []
    reached = 0
    for start, end in [*spans, (total, total)]:
        last = min(start, total)
        if reached < last and speech.count(1, reached, last) * FRAME >= HOLE_SPEECH:
            found.append(
                (
                    round(speech.find(1, reached, last) * FRAME, 2),
                    round((speech.rfind(1, reached, last) + 1) * FRAME, 2),
                )
            )
        reached = max(reached, end)
    return tuple(found)


def hole_lines(cues: Sequence[Cue], speech: bytes, holes: Holes) -> frozenset[int]:
    """The lines, by number, said in a hole. A subtitle not yet in sync can be off by seconds, and by different amounts
    in different parts, so each line is first moved by the shift that lays the whole subtitle on the speech, then by
    the one that lays its stretch."""
    if not holes:
        return frozenset()
    whole = stretches(cues, speech, length=len(speech) * FRAME, search=_WHOLE_SEARCH)
    first = whole[0][2] if whole else 0.0
    laid = [replace(cue, start=cue.start + first, end=cue.end + first) for cue in cues]
    local = {start: shift for start, _, shift in stretches(laid, speech, search=_PICK_SEARCH)}
    found = set()
    for number, cue in enumerate(laid):
        shift = local.get(cue.start // STRETCH * STRETCH, 0.0)
        if any(
            start - _PICK_MARGIN <= cue.start + shift and cue.end + shift <= end + _PICK_MARGIN for start, end in holes
        ):
            found.add(number)
    return frozenset(found)


def hole_lines_at(cues: Sequence[Cue], found: Anchors, holes: Holes) -> frozenset[int]:
    """The lines, by number, said in a hole, each laid at the level of its piece of the meaning anchors `found`."""
    return frozenset(
        number
        for piece in found.pieces
        for number in range(piece.first, piece.last + 1)
        if any(
            start - _PICK_MARGIN <= cues[number].start * found.scale + piece.level
            and cues[number].end * found.scale + piece.level <= end + _PICK_MARGIN
            for start, end in holes
        )
    )


def place(cues: Sequence[Cue], others: Sequence[Cue], lines: Collection[int], speech: bytes, holes: Holes) -> list[Cue]:
    """The subtitle `cues` with its lines outside the holes as the engine moved them (`others`, in order) and each of
    `lines`, which the engine did not see, moved by the shift of the engine's lines either side of it, interpolated by
    time, then into its hole: its start onto the hole's speech, after the line before it there, and its end no later
    than the hole's."""
    kept = [number for number in range(len(cues)) if number not in lines]
    moved = dict(zip(kept, others, strict=True))
    placed: list[Cue] = []
    for number, cue in enumerate(cues):
        if number in moved:
            placed.append(moved[number])
            continue
        at = bisect_left(kept, number)
        sides = [(cues[side].start, moved[side].start - cues[side].start) for side in kept[max(at - 1, 0) : at + 1]]
        shift = _between(sides, cue.start)
        start = cue.start + shift
        first, last = min(holes, key=lambda hole: max(hole[0] - start, start - hole[1], 0.0))
        length = cue.end - cue.start
        start = min(max(start, first), max(first, last - length))
        if number - 1 in lines and placed:
            start = max(start, placed[-1].end)
        heard = speech.find(1, round(start / FRAME), round(last / FRAME))
        if heard >= 0:
            start = heard * FRAME
        # A hole with more lines than time: the last keep their length past its end rather than vanish.
        end = min(start + length, last)
        placed.append(replace(cue, start=start, end=end if end > start else start + length))
    return placed


def _between(sides: Sequence[tuple[float, float]], at: float) -> float:
    """The shift at `at` between two lines given by their time and shift, or that of the one there is."""
    if len(sides) < 2:
        return sides[0][1] if sides else 0.0
    (before, early), (after, late) = sides
    return early if after <= before else early + (late - early) * (at - before) / (after - before)


def uses_meaning(language: Language | None, reference: Language | None) -> bool:
    """Whether the meaning model can pair a subtitle in `language` with a reference in `reference`: both covered, or
    not known (the anchors' own trust then decides)."""
    return all(given is None or covers(given) for given in (language, reference))


def sync_runner(
    adapters: Mapping[str, SyncAdapter], meaning: Callable[[], MeaningModel] | None = None, model: str = ""
) -> Runner:
    """The runner of the sync step, taking the engine the step names from `adapters`, by name. The engine's result is
    kept beside the step's, and the step's result is that, or a byte copy of the subtitle it was given where it is in
    sync, so it always exists. Unless the step keeps them, the engine works against the reference without its sound
    descriptions. With a speech map, the subtitle's lines said in a hole of the reference are left out of the engine's
    work and placed by their neighbours and the speech, or laid on the burned-in captions read there (`captions` of the
    work), where a hole has two or more. With `meaning` (which opens the model whose digest is `model`)
    and a text reference, the subtitle's lines are first paired with the reference's by meaning; where the pairs are
    trusted and show a frame-rate change, the subtitle is stretched by it before the engine, which then looks for no
    ratio of its own; where they show the subtitle made of two parts or more at different levels (another cut of the
    video), each part is moved by its own level in place of the engine's one result, unless the engine is set to one
    shift. Where the engine's result is kept with trusted pairs, each of their pieces is compared with where the result
    put its lines, which judges the result in place of the engine's own doubt."""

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
        anchors_path(work.output).unlink(missing_ok=True)
        speech = work.speech.read_bytes() if work.speech is not None and work.speech.is_file() else None
        captions = read_cues(work.captions) if work.captions is not None and work.captions.is_file() else []
        said = heard_sentences(work.words)
        captioned = heard = 0
        found_holes: Holes = ()
        lines: frozenset[int] = frozenset()
        meant, stretch = "", 1.0
        trusted: Anchors | None = None
        spoken: list[Cue] = []
        progress = work.progress
        with tempfile.TemporaryDirectory(dir=work.output.parent, ignore_cleanup_errors=True) as scratch:
            reference = work.reference
            source = work.source
            if reference is not None:
                cues = read_cues(reference, work.reference_language)
                spoken = without_sounds(cues)
                if speech is not None:
                    found_holes = holes(cues, speech)
                if meaning is not None:
                    if not uses_meaning(work.language, work.reference_language):
                        unknown = next(
                            given for given in (work.language, work.reference_language) if given and not covers(given)
                        )
                        meant = f"{MEANING_UNCOVERED}:{unknown.alpha3}"
                    else:
                        found, meant = _paired(work, spoken, meaning, model, cancel)
                        if found is not None:
                            write_anchors(anchors_path(work.output), found)
                            trusted = found if found.trusted else None
                            if found.trusted and found.stretch is not None:
                                stretch = found.stretch
                                source = Path(scratch) / f"stretched{work.source.suffix}"
                                write_cues(
                                    source,
                                    _stretched(read_cues(work.source, work.language), stretch),
                                    like=work.source,
                                    language=work.language,
                                )
                            if progress is not None:
                                whole = progress
                                progress = lambda fraction: whole(0.5 + fraction / 2)  # noqa: E731
                if not keep_sounds and len(spoken) < len(cues):
                    reference = Path(scratch) / reference.name
                    write_cues(reference, spoken, language=work.reference_language)
            request = SyncRequest(
                source,
                work.video,
                reference,
                moved,
                settings,
                work.language,
                progress=progress,
                cancel=cancel,
                stretched=stretch != 1.0,
            )
            original = read_cues(work.source, work.language)
            given = read_cues(source, work.language)
            if speech is not None:
                lines = (
                    hole_lines_at(original, trusted, found_holes)
                    if trusted is not None
                    else hole_lines(given, speech, found_holes)
                )
            if lines and speech is not None:
                source = Path(scratch) / work.source.name
                others = [cue for number, cue in enumerate(given) if number not in lines]
                write_cues(source, others, like=work.source, language=work.language)
                outcome = adapter.sync(replace(request, subtitle=source))
                others = read_cues(moved, work.language)
                if len(others) == len(given) - len(lines):
                    done = place(given, others, lines, speech, found_holes)
                    if captions or said:
                        done, captioned, heard = onto_captions(
                            done, lines, captions, found_holes, speech, _PICK_MARGIN, said
                        )
                    write_cues(moved, done, like=moved, language=work.language)
                else:
                    # An engine that joins or drops lines leaves no neighbours to place the others by.
                    lines = frozenset()
                    outcome = adapter.sync(request)
            else:
                outcome = adapter.sync(request)
        laid: Laid | None = None
        single = False
        unused: Parts = ()
        groups: list[list[tuple[int, float]]] = []
        if trusted is not None:
            # The stretch the pieces fit best, not the engine's: on a file of another cut alass takes 0.999 for none.
            groups = _pieces(trusted, original, spoken)
            single = len(groups) > 1 and one_shift(adapter.name, settings)
            if len(groups) > 1:
                laid = lay(original, groups, trusted.scale, spoken, lines)
            if laid is not None and single:
                unused, laid = laid.parts, None
            elif laid is not None:
                done = list(laid.cues)
                if lines and speech is not None:
                    done = place(original, done, lines, speech, found_holes)
                if speech is not None:
                    # After the hole lines, which are placed by the shifts their neighbours were laid with.
                    done = onto_voice(done, original, trusted.scale, laid.guessed, speech)
                laid_captioned = laid_heard = 0
                if (captions or said) and lines:
                    done, laid_captioned, laid_heard = onto_captions(
                        done, lines, captions, found_holes, speech, _PICK_MARGIN, said
                    )
                if speech is None or _off(done, speech, found_holes) <= _off(
                    read_cues(moved, work.language), speech, found_holes
                ):
                    write_cues(moved, done, like=work.source, language=work.language)
                    captioned, heard = laid_captioned, laid_heard
                else:
                    unused, laid = laid.parts, None
        result = read_cues(moved, work.language)
        compared: tuple[Stretches, Stretches] = ((), ())
        # An engine that joins or drops lines leaves no line to compare with its pair.
        if trusted is not None and laid is None and len(result) == len(original):
            compared = (
                off_pairs(result, original, groups, trusted.scale, lines),
                off_pairs(original, original, groups, trusted.scale, lines),
            )
        read: tuple[Stretches, Stretches] = ((), ())
        if speech is not None:
            # The subtitle as it was, not as stretched: kept as it was where it is in sync.
            read = (
                stretches(result, speech, found_holes, spans=windows(laid.parts) if laid is not None else None),
                stretches(original, speech, found_holes),
            )
        unchecked = (
            held(found_holes)
            if laid is None
            else tuple(span for span in windows(laid.parts) if _holds(found_holes, span))
        )
        found = SyncFound(
            adapter.name,
            outcome.offset,
            outcome.scale * stretch,
            outcome.score,
            outcome.unsure,
            outcome.length,
            {key: value for key, value in adapter.defaults.items() if key in JUDGED},
            *read,
            placed=len(lines),
            unchecked=unchecked,
            captioned=captioned,
            heard=heard,
            meaning=meant,
            stretch=stretch,
            parts=laid.parts if laid is not None else (),
            unplaced=laid.spread if laid is not None else 0,
            largest=(
                round(max(abs(after.start - before.start) for after, before in zip(result, original, strict=True)), 3)
                if laid is not None
                else 0.0
            ),
            one_shift=single,
            pairs_off=compared[0],
            pairs_off_kept=compared[1],
            unused=unused,
        )
        _write(work.output, found)
        settle(work.output, work.source, dict(work.step.settings))

    return run


def _pieces(found: Anchors, original: Sequence[Cue], spoken: Sequence[Cue]) -> list[list[tuple[int, float]]]:
    """The steady pairs of each piece of the anchors `found`, between the subtitle as the sync was given it and the
    reference's `spoken` cues."""
    pairs = [(line, cue) for line, cue, _ in found.pairs]
    starts = [cue.start for cue in original], [cue.start for cue in spoken]
    return joined(steady_runs(pairs, *starts, found.scale)[0])


def shift_runner(work: StepWork, cancel: threading.Event | None) -> None:
    """The shift step: the sync's result with the stretches the user shifted moved, and the sync's report with its
    checks made again on the shifted lines, on the speech map and against the meaning pairs the sync was judged by. No
    engine runs. Where a check cannot be made again, for want of its map or its reference, a shifted stretch is read
    less its shift."""
    if work.source is None:
        raise ValueError("shifting needs the synced subtitle")
    shifts = shifts_of(work.step)
    cues = read_cues(work.source, work.language)
    laid = lay_shifts(cues, shifts)
    if any(laid.moves):
        write_cues(work.output, laid.cues, like=work.source, language=work.language)
    else:
        shutil.copyfile(work.source, work.output)
    found = _read(work.source)
    if found is None:
        _report_path(work.output).unlink(missing_ok=True)
        return
    applied = [shift for shift, held in zip(shifts, laid.laid, strict=True) if held]
    # A subtitle found in sync is the step's result as it was given, and was checked as such.
    unsynced = work.unsynced if work.unsynced is not None and work.unsynced.is_file() else None
    in_sync = unsynced is not None and unsynced.read_bytes() == work.source.read_bytes()
    speech = work.speech.read_bytes() if work.speech is not None and work.speech.is_file() else None
    reference = (
        read_cues(work.reference, work.reference_language)
        if work.reference is not None and work.reference.is_file()
        else None
    )
    found_holes = holes(reference, speech) if reference is not None and speech is not None else ()
    before = found.kept if in_sync else found.moved
    if speech is not None and before:
        spans = windows(found.parts) if found.parts and not in_sync else None
        read = stretches(laid.cues, speech, found_holes, spans=spans)
    else:
        read = _less(before, applied, pairs=False)
    compared = found.pairs_off_kept if in_sync else found.pairs_off
    anchored = read_anchors(anchors_path(work.source))
    given = read_cues(unsynced, work.language) if unsynced is not None else []
    if compared and anchored is not None and reference is not None and len(given) == len(cues):
        groups = _pieces(anchored, given, without_sounds(reference))
        left_out = hole_lines_at(given, anchored, found_holes)
        compared = off_pairs(laid.cues, given, groups, anchored.scale, left_out)
    else:
        compared = _less(compared, applied, pairs=True)
    _write(
        work.output,
        replace(
            found,
            moved=read,
            kept=read,
            pairs_off=compared,
            pairs_off_kept=compared,
            shifted=len(applied),
            before=before if applied else (),
        ),
    )


def _less(read: Stretches, shifts: Sequence[Shift], *, pairs: bool) -> Stretches:
    """The stretches as read before, each less the shift made on it."""
    by = {(shift.start, shift.end): shift.by for shift in shifts if shift.pairs is pairs}
    return tuple((start, end, round(off - by.get((start, end), 0.0), 3)) for start, end, off in read)


def _off(cues: Sequence[Cue], speech: bytes, found_holes: Holes) -> float:
    """How far, in all, the stretches of `cues` lie off the speech. A result in parts that lies further off than the
    engine's has a part wrong; on files whose truth is known the parts never lay further off."""
    return sum(abs(shift) for *_, shift in stretches(cues, speech, found_holes))


def _paired(
    work: StepWork,
    cues: Sequence[Cue],
    meaning: Callable[[], MeaningModel],
    model: str,
    cancel: threading.Event | None,
) -> tuple[Anchors | None, str]:
    """The meaning anchors of the step's subtitle against the reference's spoken `cues`, with what became of them; no
    anchors where the model does not open."""
    try:
        opened = meaning()
    except MeaningError as error:
        return None, f"{MEANING_FAILED}:{error}"
    progress = work.progress

    def check() -> None:
        if cancel is not None and cancel.is_set():
            raise ProcessCancelledError("cancelled", ["meaning"])

    def embed(texts: Sequence[str]) -> np.ndarray:
        return opened.vectors(texts, cancel, (lambda done: progress(done / 2)) if progress is not None else None)

    lines = read_cues(work.source, work.language) if work.source is not None else []
    return anchors(lines, cues, embed, model, check, work.frame_rate), MEANING_MADE


def _stretched(cues: Sequence[Cue], stretch: float) -> list[Cue]:
    return [replace(cue, start=cue.start * stretch, end=cue.end * stretch) for cue in cues]


def anchors_path(output: Path) -> Path:
    """Where the meaning anchors of the sync step that wrote `output` are kept."""
    return output.with_name(output.name + _ANCHORS)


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
        for name in ("moved", "kept", "parts", "pairs_off", "pairs_off_kept", "unused", "before"):
            found[name] = tuple((float(start), float(end), float(value)) for start, end, value in found.get(name, ()))
        found["unchecked"] = tuple((float(start), float(end)) for start, end in found.get("unchecked", ()))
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
