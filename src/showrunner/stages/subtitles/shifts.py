"""Stretches of a synced subtitle the user shifted, laid over the sync's lines before the steps after it.

A shift names the lines it moves by their starts as the sync made them, so it is laid only on a result that still has
them there: another result, made by a changed setting, gets none of it, and the shift is said not to be laid. A line is
moved by one shift at most. All shifts are laid together: each line moves as far as its shift asks and its neighbours
allow, so two neighbouring stretches shifted alike move as one, and a line at an edge stops at the line that stays.

When the shifts of a file change, the edits laid over its finished lines move with their lines (`follow`).
"""

from __future__ import annotations

from bisect import bisect_left
from collections.abc import Collection, Sequence
from dataclasses import dataclass, replace
from itertools import pairwise

from showrunner.core.cue import Cue
from showrunner.stages.subtitles.edits import MATCH_WINDOW, Anchor, Edit, MovedEdit, retimed

_SAME = 0.05  # seconds a line's start may differ by and be where the shift found it: the step a stretch is read with
_FOUND = 0.9  # the part of a shift's lines to be found for it to be laid: a cleanup change drops or adds a few
_TIMES = 3  # decimals times are kept with: whole milliseconds


@dataclass(frozen=True, slots=True)
class Shift:
    """A stretch the user shifted."""

    start: float  # the stretch as it was measured
    end: float
    by: float  # seconds its lines move; positive is later
    pairs: bool  # it lay off the meaning pairs; off the speech otherwise
    runs: tuple[tuple[float, ...], ...]  # the starts of the lines it moves, by run of neighbouring lines


@dataclass(frozen=True, slots=True)
class Shifted:
    cues: tuple[Cue, ...]  # the lines as shifted, in the order they were given
    moves: tuple[float, ...]  # the seconds each moved by
    owners: tuple[int | None, ...]  # the shift that moves each line, by its place among the shifts
    laid: tuple[bool, ...]  # whether each shift was laid


def make_shift(
    cues: Sequence[Cue], lines: Collection[int], start: float, end: float, by: float, pairs: bool
) -> Shift | None:
    """The shift of `lines` (by number) of the sync's `cues`; None where there are none."""
    order = _order(cues)
    runs: list[list[float]] = []
    last = -2
    for at, number in enumerate(order):
        if number in lines:
            if at != last + 1:
                runs.append([])
            runs[-1].append(cues[number].start)
            last = at
    return Shift(start, end, round(by, 2), pairs, tuple(tuple(run) for run in runs)) if runs else None


def lay_shifts(cues: Sequence[Cue], shifts: Sequence[Shift]) -> Shifted:
    """The sync's `cues` with the shifts laid over them."""
    order = _order(cues)
    starts = [cues[number].start for number in order]
    owners: list[int | None] = [None] * len(cues)  # by place in `order`
    laid = []
    for number, shift in enumerate(shifts):
        runs = [[at for start in run if (at := _at(starts, start)) is not None] for run in shift.runs]
        held = sum(len(run) for run in runs) >= _FOUND * sum(len(run) for run in shift.runs)
        laid.append(held)
        for run in runs if held else ():
            # A line put back inside a run since it was shifted moves with it.
            for at in range(run[0], run[-1] + 1) if run else ():
                if owners[at] is None:
                    owners[at] = number
    moves = _room([cues[number] for number in order], [0.0 if n is None else shifts[n].by for n in owners])
    by_line: dict[int, tuple[float, int | None]] = {
        number: (move, owner) for number, move, owner in zip(order, moves, owners, strict=True)
    }
    return Shifted(
        tuple(_moved(cue, by_line[number][0]) for number, cue in enumerate(cues)),
        tuple(by_line[number][0] for number in range(len(cues))),
        tuple(by_line[number][1] for number in range(len(cues))),
        tuple(laid),
    )


def _room(cues: Sequence[Cue], wished: Sequence[float]) -> list[float]:
    """How far each line, in order of start, moves: as wished, but never past where its neighbours then lie, and
    never overlapping them more than it did."""
    moves = [max(move, -cue.start) if move < 0 else move for cue, move in zip(cues, wished, strict=True)]
    gaps = [max(0.0, after.start - before.end) for before, after in pairwise(cues)]
    for at in reversed(range(len(gaps))):
        if moves[at] > 0:
            moves[at] = min(moves[at], max(moves[at + 1], 0.0) + gaps[at])
    for at, gap in enumerate(gaps):
        if moves[at + 1] < 0:
            moves[at + 1] = min(max(moves[at + 1], moves[at] - gap), 0.0)
    return [round(move, _TIMES) for move in moves]


def follow(edits: Sequence[Edit], cues: Sequence[Cue], before: Shifted, after: Shifted, resplit: bool) -> list[Edit]:
    """The edits moved as their lines move when the shifts laid over the sync's `cues` change from `before` to `after`.
    With `resplit` a later step gives the lines times of its own, so an edit moved remembers from where."""
    order = sorted(range(len(cues)), key=lambda number: before.cues[number].start)
    starts = [before.cues[number].start for number in order]

    def move(anchor: Anchor) -> float:
        at = bisect_left(starts, anchor.start)
        near = [order[n] for n in range(max(at - 2, 0), min(at + 3, len(order)))]
        if not near:
            return 0.0

        def apart(number: int) -> tuple[bool, float]:
            away = abs(before.cues[number].start - anchor.start)
            return cues[number].text != anchor.text or away > MATCH_WINDOW, away

        number = min(near, key=apart)
        return round(after.moves[number] - before.moves[number], _TIMES)

    found: list[Edit] = []
    for edit in edits:
        by = [move(anchor) for anchor in edit.anchors]
        if not any(by):
            found.append(edit)
            continue
        anchors = tuple(
            replace(a, start=round(a.start + m, _TIMES), end=round(a.end + m, _TIMES))
            for a, m in zip(edit.anchors, by, strict=True)
        )
        lines = retimed(edit.lines, by)
        total = round((edit.moved if isinstance(edit, MovedEdit) else 0.0) + by[0], _TIMES)
        found.append(MovedEdit(anchors, lines, total) if resplit and total else Edit(anchors, lines))
    return found


def _order(cues: Sequence[Cue]) -> list[int]:
    return sorted(range(len(cues)), key=lambda number: cues[number].start)


def _at(starts: Sequence[float], start: float) -> int | None:
    """The place of the line that starts at `start`, the nearest within `_SAME`."""
    at = bisect_left(starts, start)
    near = min((n for n in (at - 1, at) if 0 <= n < len(starts)), key=lambda n: abs(starts[n] - start), default=None)
    return near if near is not None and abs(starts[near] - start) <= _SAME else None


def _moved(cue: Cue, by: float) -> Cue:
    return replace(cue, start=round(cue.start + by, _TIMES), end=round(cue.end + by, _TIMES)) if by else cue
