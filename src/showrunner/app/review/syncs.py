"""The sync of a finished subtitle as the Review screen goes through it: its stretches off the speech or the meaning
pairs, the ones the user shifted, and the shift step run at once on the kept results, so the check says how the
shifted lines lie before Apply.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace

from showrunner.app.batches.edits import FileEdits
from showrunner.app.jobs.results import ResultStore
from showrunner.core.cue import Cue, read_cues
from showrunner.stages.subtitles import FinishedSubtitle, StepKind, SubtitlePlan
from showrunner.stages.subtitles.shifts import Shift, Shifted, follow, lay_shifts, make_shift
from showrunner.stages.subtitles.starts import FRAME
from showrunner.stages.subtitles.sync import SEARCH, SyncReport, settle, shift_runner
from showrunner.stages.subtitles.work import StepWork


@dataclass(frozen=True, slots=True)
class Stretch:
    """A stretch of a synced subtitle that lies off the speech or its meaning pairs."""

    start: float
    end: float
    by: float  # the shift that would lay it there, in seconds; positive is later
    pairs: bool  # off the meaning pairs; off the speech otherwise
    whole: bool  # a whole part of a result moved in parts
    lines: tuple[int, ...]  # the lines in it, by number
    free: tuple[int, ...]  # those of them no shift moves yet

    @property
    def measured(self) -> bool:
        """Whether `by` is a measurement: the best shift on the speech at the edge of the search may lie beyond."""
        return self.pairs or abs(self.by) < SEARCH

    @property
    def taken(self) -> bool:
        """Whether most of its lines are moved already, which leaves nothing to shift."""
        return 2 * len(self.free) < len(self.lines) or not self.free

    @property
    def can_shift(self) -> bool:
        return self.measured and not self.taken


@dataclass(frozen=True, slots=True)
class LaidShift:
    """A shift the user made and what became of it."""

    shift: Shift
    lines: int  # how many it moves; as many as it was made for where it is not laid
    laid: bool  # its lines are still where it was made
    now: float | None  # seconds the stretch lies off by with it; None where it was not read again


@dataclass(frozen=True, slots=True)
class SyncState:
    report: SyncReport
    cues: tuple[Cue, ...]  # the sync's lines, before any shift
    shifted: Shifted
    stretches: tuple[Stretch, ...] = ()
    shifts: tuple[LaidShift, ...] = ()

    @property
    def unlaid(self) -> bool:
        return any(not shift.laid for shift in self.shifts)

    @property
    def to_review(self) -> bool:
        """Whether the user has something to decide here: the sync, or a shift that is not laid."""
        return self.report.needs_look or self.unlaid

    @property
    def listed(self) -> bool:
        return self.to_review or bool(self.shifts)


def run_shifts(store: ResultStore, plan: SubtitlePlan, finished: FinishedSubtitle, rules: str = "") -> bool:
    """Run the finished subtitle's shift step on the sync's kept result, as Apply would; False where it has none, the
    sync is not kept or the step's result is. `rules` is the fingerprint of the rules an OCR reference is read with."""
    at = next((n for n, step in enumerate(finished.steps) if step.kind is StepKind.SHIFT), None)
    if at is None or not (synced := store.output(plan, finished, at - 1)).is_file():
        return False
    unsynced = (
        store.output(plan, finished, at - 2)
        if at > 1
        else finished.paired.path
        if finished.paired is not None
        else None
    )
    if unsynced is not None and unsynced.is_file():
        settle(synced, unsynced, dict(finished.steps[at - 1].settings))
    reference, speech = store.worked_against(plan, rules), store.checked_on(plan)
    inputs = [plan.video, synced, *(path for path in (reference, speech) if path is not None and path.is_file())]
    output = store.output(plan, finished, at)
    if store.kept(output, inputs):
        return False
    language = plan.reference.track.language if plan.reference and plan.reference.track else None
    work = StepWork(
        finished.steps[at],
        plan.video,
        synced,
        reference,
        finished.language,
        None,
        output,
        language,
        speech=speech,
        unsynced=unsynced,
    )
    shift_runner(work, None)
    store.keep(output, inputs)
    return True


def sync_state(
    store: ResultStore, plan: SubtitlePlan, finished: FinishedSubtitle, shifts: Sequence[Shift]
) -> SyncState | None:
    """What the finished subtitle's sync found and what the user did about it; None before it has run, or for one with
    no sync. The lines are read only where there is something to list."""
    report = store.sync_report(plan, finished)
    if report is None:
        return None
    if not report.needs_look and not shifts:
        return SyncState(report, (), lay_shifts((), ()))
    at = next(n for n, step in enumerate(finished.steps) if step.kind is StepKind.SYNC)
    try:
        cues = tuple(read_cues(store.output(plan, finished, at), finished.language))
    except (OSError, ValueError):
        return None
    shifted = lay_shifts(cues, shifts)
    parts = {(start, end) for start, end, _ in report.parts}
    off = [(*stretch, True) for stretch in report.off_pairs] + [(*stretch, False) for stretch in report.off_speech]
    stretches = []
    for start, end, by, pairs in off if report.needs_look else ():
        lines = tuple(n for n, cue in enumerate(shifted.cues) if start <= (cue.start + cue.end) / 2 < end)
        free = tuple(n for n in lines if shifted.owners[n] is None)
        stretches.append(Stretch(start, end, by, pairs, (start, end) in parts, lines, free))
    return SyncState(
        report,
        cues,
        shifted,
        tuple(sorted(stretches, key=lambda stretch: (stretch.start, stretch.pairs))),
        tuple(
            LaidShift(
                shift,
                shifted.owners.count(number) if laid else sum(len(run) for run in shift.runs),
                laid,
                _now(report, shift) if laid else None,
            )
            for number, (shift, laid) in enumerate(zip(shifts, shifted.laid, strict=True))
        ),
    )


def _now(report: SyncReport, shift: Shift) -> float | None:
    """How far off the stretch of `shift` is read with it laid: the reading over the most of it."""
    if not report.shifted:
        return None  # not checked again yet
    by = shift.by if shift.pairs else 0.0  # a piece of pairs is where its lines are; a stretch of speech stays

    def over(read: tuple[float, float, float]) -> float:
        return min(read[1], shift.end + by) - max(read[0], shift.start + by)

    read = max(report.read_pairs if shift.pairs else report.read_speech, key=over, default=None)
    return read[2] if read is not None and over(read) > 0 else None


def shift_all(state: SyncState, only: Stretch | None = None) -> list[Shift]:
    """The shifts of the file with every stretch that can be shifted, or `only` that one, shifted too. The pairs'
    stretches go first, being measured on the lines themselves; a stretch most of whose lines are then moved is left."""
    made = [held.shift for held in state.shifts]
    taken: set[int] = set()
    chosen = [only] if only is not None else sorted(state.stretches, key=lambda s: (not s.pairs, s.start))
    for stretch in chosen:
        left = replace(stretch, free=tuple(n for n in stretch.free if n not in taken))
        if not left.can_shift:
            continue
        found = make_shift(state.cues, set(left.free), left.start, left.end, left.by, left.pairs)
        if found is not None:
            made.append(found)
            taken.update(left.free)
    return made


def with_file_shifts(
    held: FileEdits, state: SyncState, shifts: Sequence[Shift], finished: FinishedSubtitle
) -> FileEdits:
    """The user's work on a file with other shifts: its edits move with their lines."""
    resplit = any(step.kind is StepKind.RESPLIT for step in finished.steps)
    after = lay_shifts(state.cues, shifts)
    edits = follow(held.edits, state.cues, state.shifted, after, resplit)
    return replace(held, edits=tuple(edits), shifts=tuple(shifts))


def voiced(speech: bytes, start: float, end: float) -> list[tuple[float, float]]:
    """The runs of voice on the map between two times, in seconds."""
    first, last = max(0, round(start / FRAME)), min(len(speech), round(end / FRAME))
    found = []
    at = speech.find(1, first, last)
    while at >= 0:
        stop = speech.find(0, at, last)
        stop = last if stop < 0 else stop
        found.append((at * FRAME, stop * FRAME))
        at = speech.find(1, stop, last)
    return found
