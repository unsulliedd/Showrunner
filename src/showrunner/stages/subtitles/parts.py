"""A subtitle laid part by part: where the meaning anchors show a subtitle made for another cut of the video, each
part is moved by its own level instead of one shift for the whole file.

A part's level is the median offset of its anchors (a reference cue's start less its line's stretched start). A paired
line far from its part's level keeps its own offset: a scene too short to make a part of its own. The lines between two
paired lines of different offsets (no partner, a wrong pair) go to one side up to some line and to the other after it,
wherever they then lie best on the reference's spoken cues. Where the later side comes back before the earlier (the
subtitle holds a stretch the video lacks) and such lines have no room left, they are spread between the paired lines
either side, in order, and counted: no line is dropped.
"""

from __future__ import annotations

import statistics
from bisect import bisect_left, bisect_right
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass, replace
from itertools import accumulate, pairwise

from showrunner.core.cue import Cue
from showrunner.stages.subtitles.starts import FRAME

# Measured: a step this small between two pieces lies in the reference's starts, not in a cut of the video.
JOIN_BELOW = 0.5
# A paired line this far from its part's level keeps its own offset.
OWN_BEYOND = 1.0
_SHORTEST = 0.1  # seconds a spread line keeps at least
# Measured on files whose truth is known: a sync's piece lies within 0.92 s of its meaning pairs where right and 1.04 s
# or more where wrong; a few lines a cut sends elsewhere hide in a piece's median, but five pairs in a row more than
# 2 s off find them, where 1 s scatters on a cartoon's pairs.
OFF_PAIRS = 1.0
RUN_PAIRS, RUN_OFF = 5, 2.0

type Run = Sequence[tuple[int, float]]  # (line, offset) of the steady pairs of one piece


@dataclass(frozen=True, slots=True)
class Laid:
    """The subtitle's lines laid part by part, the lines left out excepted."""

    cues: tuple[Cue, ...]  # in the subtitle's order
    numbers: tuple[int, ...]  # the line each of `cues` is
    parts: tuple[tuple[float, float, float], ...]  # each part's first and last second in the video, and its level
    spread: int  # the lines with no room in the video, spread between their paired neighbours


def joined(runs: Sequence[Run]) -> list[list[tuple[int, float]]]:
    """The runs with each one less than `JOIN_BELOW` from the one before it joined to it."""
    groups: list[list[tuple[int, float]]] = []
    for run in runs:
        if groups and abs(level(groups[-1]) - level(run)) < JOIN_BELOW:
            groups[-1].extend(run)
        else:
            groups.append(list(run))
    return groups


def level(run: Run) -> float:
    return statistics.median(offset for _, offset in run)


def lay(
    lines: Sequence[Cue], groups: Sequence[Run], scale: float, spoken: Sequence[Cue], left_out: Collection[int]
) -> Laid:
    """`lines` stretched by `scale` and moved part by part (`groups`, the steady pairs of each part in order), against
    the reference's `spoken` cues; the lines in `left_out` are not laid."""
    levels = [level(group) for group in groups]
    paired: dict[int, tuple[int, float]] = {}
    for number, group in enumerate(groups):
        for line, offset in group:
            if line not in left_out:
                paired[line] = (number, offset if abs(offset - levels[number]) > OWN_BEYOND else levels[number])
    order = [number for number in range(len(lines)) if number not in left_out]
    anchored = [number for number in order if number in paired]
    if not anchored:
        raise ValueError("no paired line to lay the parts by")
    shown = _shown(spoken)
    given = dict(paired)
    for number in order:
        if number < anchored[0]:
            given[number] = paired[anchored[0]]
        elif number > anchored[-1]:
            given[number] = paired[anchored[-1]]

    def at(number: int, offset: float) -> Cue:
        cue = lines[number]
        return replace(cue, start=cue.start * scale + offset, end=cue.end * scale + offset)

    spread = 0
    placed: dict[int, Cue] = {}
    for before, after in pairwise(anchored):
        between = order[bisect_right(order, before) : bisect_left(order, after)]
        if not between:
            continue
        if paired[before] == paired[after]:
            given.update(dict.fromkeys(between, paired[before]))
            continue
        first, last = at(before, paired[before][1]), at(after, paired[after][1])
        # A split is judged first by the lines it leaves room for, then by the cues they fall on.
        early = [_judged(at(n, paired[before][1]), first, last, shown) for n in between]
        late = [_judged(at(n, paired[after][1]), first, last, shown) for n in between]
        heads = [(0, 0), *accumulate(early, lambda a, b: (a[0] + b[0], a[1] + b[1]))]
        tails = [(0, 0), *accumulate(reversed(late), lambda a, b: (a[0] + b[0], a[1] + b[1]))]
        middle = sum(1 for number in between if number <= (before + after) // 2)
        split = max(
            range(len(between) + 1),
            key=lambda k: (
                heads[k][0] + tails[len(between) - k][0],
                heads[k][1] + tails[len(between) - k][1],
                -abs(k - middle),
            ),
        )
        given.update({number: paired[before] if k < split else paired[after] for k, number in enumerate(between)})
        laid = [at(number, given[number][1]) for number in between]
        if any(cue.start < first.start or cue.start > last.start for cue in laid):
            # No room: the video lacks this stretch of the subtitle.
            room = last.start - first.end
            slot = max(room / len(between), _SHORTEST)
            for k, (number, cue) in enumerate(zip(between, laid, strict=True)):
                start = first.end + k * slot
                placed[number] = replace(cue, start=start, end=start + min(cue.end - cue.start, slot))
            spread += len(between)
    cues = tuple(placed.get(number) or at(number, given[number][1]) for number in order)
    spans: dict[int, list[float]] = {}
    for number, cue in zip(order, cues, strict=True):
        span = spans.setdefault(given[number][0], [cue.start, cue.end])
        span[0], span[1] = min(span[0], cue.start), max(span[1], cue.end)
    parts = tuple(
        (round(spans[part][0], 2), round(spans[part][1], 2), round(levels[part], 3)) for part in sorted(spans)
    )
    return Laid(cues, tuple(order), parts, spread)


def off_pairs(
    result: Sequence[Cue], lines: Sequence[Cue], groups: Sequence[Run], scale: float, left_out: Collection[int]
) -> tuple[tuple[float, float, float], ...]:
    """How far `result` (the subtitle's `lines` as a sync placed them, one for one) lies from where the meaning pairs
    put its lines: each piece of `groups` with the median over its pairs, and inside it every run of `RUN_PAIRS`
    pairs whose median lies more than `RUN_OFF` away, as (first second, last second, shift); the shift is what would
    lay it on the pairs. The lines in `left_out` were not placed by the sync and are not compared."""
    found: list[tuple[float, float, float]] = []

    def stretch(numbers: Sequence[int], apart: Sequence[float]) -> tuple[float, float, float]:
        start = min(result[number].start for number in numbers)
        end = max(result[number].end for number in numbers)
        return round(start, 2), round(end, 2), round(-statistics.median(apart), 3)

    for group in groups:
        kept = [(line, result[line].start - (lines[line].start * scale + offset)) for line, offset in group]
        kept = [(line, apart) for line, apart in kept if line not in left_out]
        if not kept:
            continue
        numbers, apart = [line for line, _ in kept], [value for _, value in kept]
        found.append(stretch(numbers, apart))
        if abs(found[-1][2]) > OFF_PAIRS:
            continue  # the piece says it already
        flagged = [
            first
            for first in range(len(kept) - RUN_PAIRS + 1)
            if abs(statistics.median(apart[first : first + RUN_PAIRS])) > RUN_OFF
        ]
        # Overlapping runs make one stretch, at the median of its pairs, without the pairs at its ends that lie near.
        for first, last in _spans(flagged, RUN_PAIRS):
            while abs(apart[first]) <= RUN_OFF:
                first += 1
            while abs(apart[last - 1]) <= RUN_OFF:
                last -= 1
            found.append(stretch(numbers[first:last], apart[first:last]))
    return tuple(found)


def _spans(firsts: Sequence[int], size: int) -> list[tuple[int, int]]:
    """The windows of `size` starting at `firsts`, overlapping ones joined, as (first, end) with the end excluded."""
    spans: list[tuple[int, int]] = []
    for first in firsts:
        if spans and first <= spans[-1][1]:
            spans[-1] = (spans[-1][0], first + size)
        else:
            spans.append((first, first + size))
    return spans


def _judged(cue: Cue, first: Cue, last: Cue, shown: Callable[[Cue], int]) -> tuple[int, int]:
    """Whether `cue` starts between its paired neighbours `first` and `last`, and the frames of cues it falls on."""
    return int(first.start <= cue.start <= last.start), shown(cue)


def _shown(spoken: Sequence[Cue]) -> Callable[[Cue], int]:
    """How many frames of a cue the reference's spoken cues are shown over."""
    total = round(max((cue.end for cue in spoken), default=0.0) / FRAME) + 1
    frames = bytearray(total)
    for cue in spoken:
        first, last = max(0, round(cue.start / FRAME)), min(total, round(cue.end / FRAME))
        frames[first:last] = b"\x01" * max(0, last - first)
    heard = [0, *accumulate(frames)]

    def shown(cue: Cue) -> int:
        first = min(max(round(cue.start / FRAME), 0), total)
        last = min(max(round(cue.end / FRAME), 0), total)
        return heard[last] - heard[first] if first < last else 0

    return shown
