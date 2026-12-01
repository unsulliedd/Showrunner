"""The line actions on a finished subtitle, one object for every view that shows its lines (the Review screen, the
Lines panel, Preview), so an action, its undo and its keys work alike wherever it is made.

Each action takes the subtitle's key in the edit layer, the steps' last result (`base`) and a line of the laid result
by its index, and writes the edit layer; False where it changes nothing. The views lay the layer again to show it.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from itertools import count
from pathlib import Path

from showrunner.app.batches.edits import EditLayer, FileEdits
from showrunner.app.jobs.results import ResultStore
from showrunner.core.cue import Cue
from showrunner.stages.subtitles import FinishedSubtitle, SubtitlePlan
from showrunner.stages.subtitles import edits as lines
from showrunner.stages.subtitles.beside import BesideError, BesideFailure, language_name, numbered_name, write_beside
from showrunner.stages.subtitles.edits import Change, Decline, Edit, Layered, lay
from showrunner.stages.subtitles.quality import check


@dataclass(frozen=True, slots=True)
class Unfit:
    """An edit that no longer finds its lines: what the steps made then, and what the user made of it."""

    number: int  # its index in the layer
    before: str  # the anchors' text, as the steps made it then
    after: str  # the edit's text


class LineActions:
    def __init__(self, layer: EditLayer, gap: float = lines.GAP) -> None:
        self.layer = layer
        self.gap = gap  # kept between a moved line and its neighbour, and between the halves of a split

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

    def revert_line(self, key: str, base: Sequence[Cue], index: int) -> bool:
        """The line, and the others its edit holds, as the steps made them."""
        laid = self.laid(key, base).lines
        if not 0 <= index < len(laid) or (number := laid[index].edit) is None:
            return False
        return self.layer.set_edits(key, lines.revert(self.layer.of(key).edits, number))

    def revert_file(self, key: str) -> bool:
        """Every edit and decline of the subtitle gone: it is as the steps make it."""
        return self.layer.set(key, FileEdits())

    def decline(self, key: str, decline: Decline, declined: bool = True) -> bool:
        return self.layer.decline(key, decline, declined)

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

    def _act(self, key: str, base: Sequence[Cue], first: int, last: int, change: Change) -> bool:
        held = self.layer.of(key).edits
        after: list[Edit] | None = lines.act(held, lay(base, held), first, last, change)
        return after is not None and self.layer.set_edits(key, after)


def save_new_file(results: ResultStore, plan: SubtitlePlan, finished: FinishedSubtitle, edits: Sequence[Edit]) -> Path:
    """Write the subtitle as laid beside the video at once, as the next free `name (n)` of its file there (or of the
    name a subtitle of its language would have), without Apply. Raises `BesideError` or OSError."""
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


def needing_look(cues: Sequence[Cue]) -> list[int]:
    """The lines the quality checks flag, in order: too fast, too short, overlapping the next."""
    report = check(cues)
    return sorted({*report.too_fast, *report.too_short, *report.overlaps})


def next_needing_look(cues: Sequence[Cue], index: int, forward: bool = True) -> int | None:
    """F8 and Shift+F8: the next or previous line that needs a look after `index`, wrapping round; None for none."""
    flagged = needing_look(cues)
    if not flagged:
        return None
    if forward:
        return next((n for n in flagged if n > index), flagged[0])
    return next((n for n in reversed(flagged) if n < index), flagged[-1])
