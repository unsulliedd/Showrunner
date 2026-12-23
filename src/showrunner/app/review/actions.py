"""The line actions on a finished subtitle, one object for every view that shows its lines (the Review screen, the
Lines panel, Preview), so an action, its undo and its keys work alike wherever it is made.

Each action takes the subtitle's key in the edit layer, the steps' last result (`base`) and a line of the laid result
by its index, and writes the edit layer; False where it changes nothing. The views lay the layer again to show it.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from itertools import count
from pathlib import Path

from showrunner.app.batches.edits import EditLayer, FileEdits
from showrunner.app.jobs.results import ResultStore
from showrunner.app.jobs.stages import keep_quality
from showrunner.core.cue import Cue, read_cues
from showrunner.stages.subtitles import FinishedSubtitle, SubtitlePlan
from showrunner.stages.subtitles import edits as lines
from showrunner.stages.subtitles.beside import (
    BesideError,
    BesideFailure,
    Recycle,
    language_name,
    numbered_copies,
    numbered_name,
    numbered_of,
    reads_as_cues,
    reads_as_original,
    write_beside,
)
from showrunner.stages.subtitles.edits import Anchor, Change, Decline, Edit, Laid, Layered, lay
from showrunner.stages.subtitles.plan import Round
from showrunner.stages.subtitles.quality import FASTEST, SHORTEST, check
from showrunner.stages.subtitles.timing import Timing, fix, fixed
from showrunner.tools.recycle import recycle as shell_recycle


@dataclass(frozen=True, slots=True)
class Unfit:
    """An edit that no longer finds its lines: what the steps made then, and what the user made of it."""

    number: int  # its index in the layer
    before: str  # the anchors' text, as the steps made it then
    after: str  # the edit's text


class LineActions:
    def __init__(self, layer: EditLayer, timing: Timing = Timing()) -> None:  # noqa: B008
        self.layer = layer
        self.timing = timing  # the place's values: its gap is kept between a moved line and its neighbour

    @property
    def gap(self) -> float:
        """Kept between a moved line and its neighbour, and between the halves of a split."""
        return self.timing.kept

    def laid(self, key: str, base: Sequence[Cue]) -> Layered:
        return lay(base, self.layer.of(key).edits)

    def edit(self, key: str, base: Sequence[Cue], index: int, text: str) -> bool:
        return self._act(key, base, index, index, lines.edit_text(text))

    def delete(self, key: str, base: Sequence[Cue], index: int) -> bool:
        return self._act(key, base, index, index, lines.delete)

    def end(self, key: str, base: Sequence[Cue], index: int, later: bool) -> bool:
        laid = self.laid(key, base).cues
        following = laid[index + 1] if index + 1 < len(laid) else None
        return self._act(
            key, base, index, index, lines.move_end(lines.STEP if later else -lines.STEP, following, self.gap)
        )

    def start(self, key: str, base: Sequence[Cue], index: int, later: bool) -> bool:
        laid = self.laid(key, base).cues
        preceding = laid[index - 1] if index > 0 else None
        by = lines.STEP if later else -lines.STEP
        return self._act(key, base, index, index, lines.move_start(by, preceding, self.gap))

    def merge(self, key: str, base: Sequence[Cue], index: int) -> bool:
        """The line and the next as one."""
        return self._act(key, base, index, index + 1, lines.merge)

    def split(self, key: str, base: Sequence[Cue], index: int, at: int) -> bool:
        return self._act(key, base, index, index, lines.split(at, self.gap))

    def words_to_next(self, key: str, base: Sequence[Cue], index: int, at: int) -> bool:
        return self._act(key, base, index, index + 1, lines.words_to_next(at))

    def words_to_previous(self, key: str, base: Sequence[Cue], index: int, at: int) -> bool:
        return index > 0 and self._act(key, base, index - 1, index, lines.words_to_previous(at))

    def fix_timing(self, key: str, base: Sequence[Cue]) -> int:
        """Every part of the timing fixes on the laid lines, as edits of one change: the place's values, the defaults
        where empty. How many lines moved."""
        return self._fix(key, base, self.timing.every())

    def stretch(self, key: str, base: Sequence[Cue], index: int) -> bool:
        """The line's end toward the place's fastest reading speed, as far as the room allows."""
        return self._fix(key, base, Timing(fastest=self.timing.fastest or FASTEST, gap=self.timing.gap), index) > 0

    def keep_end(self, key: str, base: Sequence[Cue], index: int, end: float) -> bool:
        """Decline a timing fix: the line keeps the end the steps gave it."""
        laid = self.laid(key, base).cues
        return 0 <= index < len(laid) and self._act(
            key, base, index, index, _with_end(end, laid[index].start, laid[index].text)
        )

    def fixable(self, cues: Sequence[Cue]) -> tuple[int, int, int]:
        """How many of the lines too fast, too short and overlapping the timing fix could still fix."""
        limits = self.timing.limits
        before, after = check(cues, limits), check(fixed(cues, fix(cues, self.timing.every())), limits)
        return (
            len(set(before.too_fast) - set(after.too_fast)),
            len(set(before.too_short) - set(after.too_short)),
            len(set(before.overlaps) - set(after.overlaps)),
        )

    def revert_line(self, key: str, base: Sequence[Cue], index: int) -> bool:
        """The line, and the others its edit holds, as the steps made them."""
        laid = self.laid(key, base).lines
        if not 0 <= index < len(laid) or (number := laid[index].edit) is None:
            return False
        return self.layer.set_edits(key, lines.revert(self.layer.of(key).edits, number))

    def revert_file(self, key: str) -> bool:
        """Every edit, decline and mark of the subtitle gone: it is as the steps make it. The rounds sent back stay:
        they are steps of a job that already ran them."""
        return self.layer.set(key, FileEdits(rounds=self.layer.of(key).rounds))

    def decline(self, key: str, decline: Decline, declined: bool = True) -> bool:
        return self.layer.decline(key, decline, declined)

    def mark(self, key: str, base: Sequence[Cue], index: int, marked: bool = True) -> bool:
        """Mark to translate again: the line as the steps made it, or every line an edit of it holds; or unmark."""
        laid = self.laid(key, base).lines
        if not 0 <= index < len(laid):
            return False
        return self.layer.mark(key, self._anchors(key, laid[index]), marked)

    def accept(self, key: str, base: Sequence[Cue], index: int) -> bool:
        """Accept a translated line as it is: it is kept anyway; its ✓ and ✕ go."""
        laid = self.laid(key, base).lines
        if not 0 <= index < len(laid):
            return False
        self.layer.accepted.setdefault(key, set()).update(self._anchors(key, laid[index]))
        return True

    def accepted(self, key: str, base: Sequence[Cue]) -> list[int]:
        held = self.layer.accepted.get(key, set())
        return [n for n, line in enumerate(self.laid(key, base).lines) if held & set(self._anchors(key, line))]

    def marked(self, key: str, base: Sequence[Cue]) -> list[int]:
        """The laid lines marked to translate again, by index."""
        marks = self.layer.of(key).marks
        laid = self.laid(key, base).lines
        return [n for n, line in enumerate(laid) if marks & set(self._anchors(key, line))]

    def send_back(self, key: str, base: Sequence[Cue]) -> Round:
        """The marked lines as a round sent back to be translated again, or, with none marked, every line no edit
        changed; the marks go. Empty where there is nothing to send."""
        laid = self.laid(key, base).lines
        marks = self.layer.of(key).marks
        if marks:
            lines = tuple(a for line in laid for a in self._anchors(key, line) if a in marks)
        else:
            lines = tuple(line.anchor for line in laid if line.anchor is not None)
        if lines:
            self.layer.send(key, lines)
        return lines

    def _anchors(self, key: str, line: Laid) -> tuple[Anchor, ...]:
        if line.edit is None:
            return (line.anchor,) if line.anchor is not None else ()
        return self.layer.of(key).edits[line.edit].anchors

    def undo(self, key: str) -> bool:
        return self.layer.undo(key)

    def redo(self, key: str) -> bool:
        return self.layer.redo(key)

    def unfit(self, key: str, base: Sequence[Cue]) -> list[Unfit]:
        """The edits that no longer find their lines, listed for the user to place or drop."""
        held = self.layer.of(key).edits
        return [
            Unfit(n, "\n".join(a.text for a in held[n].anchors), "\n".join(c.text for c in held[n].lines))
            for n in self.laid(key, base).unmatched
        ]

    def drop_unfit(self, key: str, number: int) -> bool:
        return self.layer.set_edits(key, lines.revert(self.layer.of(key).edits, number))

    def place_unfit(self, key: str, base: Sequence[Cue], number: int, index: int) -> bool:
        """An edit that no longer fits laid on the line the user picks: the line takes the edit's text, the edit
        goes."""
        held = self.layer.of(key).edits
        if not 0 <= number < len(held):
            return False
        text = "\n".join(cue.text for cue in held[number].lines)
        after = lines.act(
            lines.revert(held, number), lay(base, lines.revert(held, number)), index, index, lines.edit_text(text)
        )
        return after is not None and self.layer.set_edits(key, after)

    def _fix(self, key: str, base: Sequence[Cue], timing: Timing, only: int | None = None) -> int:
        held = list(self.layer.of(key).edits)
        started = list(held)
        fixes = fix(lay(base, held).cues, timing, only)
        for found in fixes:
            change = _with_end(found.after, found.start, found.text)
            after = lines.act(held, lay(base, held), found.index, found.index, change)
            held = after if after is not None else held
        return len(fixes) if held != started and self.layer.set_edits(key, held) else 0

    def _act(self, key: str, base: Sequence[Cue], first: int, last: int, change: Change) -> bool:
        held = self.layer.of(key).edits
        after: list[Edit] | None = lines.act(held, lay(base, held), first, last, change)
        return after is not None and self.layer.set_edits(key, after)


def _with_end(end: float, start: float, text: str) -> Change:
    """The end of the line at `start` with `text` set; the other lines of an edit holding several stay."""

    def change(cues: list[Cue]) -> list[Cue] | None:
        return [replace(cue, end=end) if (cue.start, cue.text) == (start, text) else cue for cue in cues]

    return change


def save_new_file(results: ResultStore, plan: SubtitlePlan, finished: FinishedSubtitle, edits: Sequence[Edit]) -> Path:
    """Write the subtitle as laid beside the video at once, as the next free `name (n)` of its file there (or of the
    name a subtitle of its language would have), without Apply. The copy is the user's: it is not recorded as written
    by the app, so nothing later takes its place. Raises `BesideError` or OSError."""
    edited = results.write_edited(plan, finished, edits)
    if edited is None:
        raise BesideError(BesideFailure.WRITE, results.final(plan, finished).name)
    video = plan.video
    name = (
        finished.target.name
        if finished.target is not None
        else language_name(video.stem, finished.language, finished.format)
    )
    taken = {p.name.casefold() for p in video.parent.iterdir()}
    free = next(n for n in count(2) if numbered_name(name, n).casefold() not in taken)
    target = video.with_name(numbered_name(name, free))
    write_beside(edited, target, finished.language, replaces=False)
    return target


def save(
    results: ResultStore,
    plan: SubtitlePlan,
    finished: FinishedSubtitle,
    edits: Sequence[Edit],
    recycle: Recycle = shell_recycle,
) -> Path:
    """Write the subtitle as laid to its own file beside the video, without Apply, and give the file that now holds
    it. The file there, or else the first of its numbered copies, is replaced only while it is still the app's own;
    one changed since stays, and with none left to replace the subtitle takes the next free number. Decided from the
    disk as it is now, not from the plan, which can be a step behind the last edit. Raises `BesideError` or
    OSError."""
    edited = results.write_edited(plan, finished, edits)
    if edited is None or finished.target is None:
        raise BesideError(BesideFailure.WRITE, results.final(plan, finished).name)
    keep_quality(results, edited, finished.language, plan.timing.limits)
    # As Apply: a subtitle that came out as its paired file went in is not copied beside it.
    if finished.paired is not None and reads_as_original(edited, finished.paired.path, finished.language):
        return finished.paired.path
    video, language = plan.video, finished.language
    numbered = numbered_of(finished.target, video)
    plain = numbered[0] if numbered is not None else finished.target
    if not plain.exists():
        write_beside(edited, plain, language, replaces=False)
        results.enter(plan, finished, edits, plain)
        return plain
    wanted = read_cues(edited, language)
    if reads_as_cues(plain, wanted, language):
        return plain
    beside = list(video.parent.iterdir())
    copies = numbered_copies(plain, beside, video)
    own = next((p for p in (plain, *copies) if results.own_earlier(plan, finished, p)), None)
    if own != plain and (held := next((p for p in copies if reads_as_cues(p, wanted, language)), None)) is not None:
        return held
    if own is not None:
        write_beside(edited, own, language, replaces=True, recycle=recycle)
        results.enter(plan, finished, edits, own)
        return own
    taken = {p.name.casefold() for p in beside}
    free = next(n for n in count(2) if numbered_name(plain.name, n).casefold() not in taken)
    target = plain.with_name(numbered_name(plain.name, free))
    write_beside(edited, target, language, replaces=False)
    results.enter(plan, finished, edits, target)
    return target


def needing_look(cues: Sequence[Cue], limits: tuple[float, float] = (SHORTEST, FASTEST)) -> list[int]:
    """The lines the quality checks flag, in order: too fast, too short, overlapping the next."""
    report = check(cues, limits)
    return sorted({*report.too_fast, *report.too_short, *report.overlaps})


def next_needing_look(
    cues: Sequence[Cue], index: int, forward: bool = True, limits: tuple[float, float] = (SHORTEST, FASTEST)
) -> int | None:
    """F8 and Shift+F8: the next or previous line that needs a look after `index`, wrapping round; None for none."""
    flagged = needing_look(cues, limits)
    if not flagged:
        return None
    if forward:
        return next((n for n in flagged if n > index), flagged[0])
    return next((n for n in reversed(flagged) if n < index), flagged[-1])
