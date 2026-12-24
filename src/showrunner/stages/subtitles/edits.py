"""The user's edits of a finished subtitle, kept apart from the steps' results and laid over them.

An edit names the lines it changes by their anchors (each line as the steps made it: start, end and text) and holds
the lines that take their place: one line for an edited text or time, none for a deleted line, one for two merged,
two for a split, two for words moved between neighbours. The anchors of one edit are neighbours in the steps' result.

Laying finds each anchor again by the same text and a start within `MATCH_WINDOW`, the nearest when several match, so
an edit holds through a rerun that moves lines a little; an edit moved with a shifted stretch before a re-split is laid
only where one place around the two it can lie at has its lines; an edit whose anchors are not all found next to each
other is not applied and is returned as unmatched, never applied elsewhere. A line is claimed by one edit at most.

The line actions work on the laid lines: the edits a range of lines belongs to are taken whole, the action changes
their lines, and one edit replaces them; an edit whose lines come out as the steps made them is dropped.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace

from showrunner.core.cue import Cue

MATCH_WINDOW = 0.5  # seconds an anchor's start may lie from the line it finds after a rerun
_MOVED_WINDOW = 1.0  # the same around the places of a moved edit: a re-split takes the nearest cue's start
STEP = 0.1  # seconds a line's start or end moves by
GAP = 0.08  # seconds kept between a moved line and its neighbour
SHORTEST = 0.1  # seconds a line stays on screen at least after a move
_TIMES = 3  # decimals times are kept with: whole milliseconds


@dataclass(frozen=True, slots=True)
class Anchor:
    """A line as the steps made it."""

    start: float
    end: float
    text: str

    @classmethod
    def of(cls, cue: Cue) -> Anchor:
        return cls(cue.start, cue.end, cue.text)


@dataclass(frozen=True, slots=True)
class Edit:
    anchors: tuple[Anchor, ...]  # neighbouring lines of the steps' result, in order
    lines: tuple[Cue, ...]  # what takes their place; none for deleted lines


@dataclass(frozen=True, slots=True)
class MovedEdit(Edit):
    """An edit whose lines the user shifted before a step that gives lines times of its own: the line lies about where
    it was moved to, or stayed about where it was. A class of its own, as stored jobs hold `Edit` as it is."""

    moved: float  # seconds its anchors were moved by


@dataclass(frozen=True, slots=True, order=True)
class Decline:
    """A cleanup change the user declined: the rule, and the line's text before cleanup. The file's clean step reads
    it and keeps that line as it was."""

    rule: str
    text: str


@dataclass(frozen=True, slots=True)
class Laid:
    """A line of the laid result and where it comes from: an edit (its index in the layer), or the steps."""

    cue: Cue
    edit: int | None = None
    anchor: Anchor | None = None  # the steps' line, for a line no edit changed


@dataclass(frozen=True, slots=True)
class Layered:
    lines: tuple[Laid, ...]
    unmatched: tuple[int, ...]  # the edits laying could not place, by index in the layer
    # Edits that deleted every line they held, by the laid line they lie before (the length of `lines` at the end).
    hidden: tuple[tuple[int, int], ...] = ()
    # The edits as laid, by the same index: one moved before a re-split names the lines it was found on.
    edits: tuple[Edit, ...] = ()

    @property
    def cues(self) -> list[Cue]:
        return [line.cue for line in self.lines]


def lay(base: Sequence[Cue], edits: Sequence[Edit]) -> Layered:
    """The steps' lines with the edits laid over them."""
    edits = settled(base, edits)
    claimed: dict[int, int] = {}  # base line -> edit
    first: dict[int, int] = {}  # edit -> the base line its lines go in place of
    unmatched: list[int] = []
    for number, edit in enumerate(edits):
        found = None if isinstance(edit, MovedEdit) else _find(base, edit.anchors, claimed)
        if found is None:
            unmatched.append(number)
            continue
        for line in found:
            claimed[line] = number
        first[number] = found[0]
    out: list[Laid] = []
    hidden: list[tuple[int, int]] = []
    for index, cue in enumerate(base):
        number = claimed.get(index)
        if number is None:
            out.append(Laid(cue, anchor=Anchor.of(cue)))
        elif first[number] == index:
            if not edits[number].lines:
                hidden.append((len(out), number))
            out += [Laid(line, edit=number) for line in edits[number].lines]
    return Layered(tuple(out), tuple(unmatched), tuple(hidden), tuple(edits))


def _find(base: Sequence[Cue], anchors: Sequence[Anchor], claimed: dict[int, int]) -> list[int] | None:
    """The base lines the anchors find, neighbours in order; None when one is missing or they lie apart."""
    if not anchors:
        return None
    candidates = [
        index
        for index, cue in enumerate(base)
        if index not in claimed and cue.text == anchors[0].text and abs(cue.start - anchors[0].start) <= MATCH_WINDOW
    ]
    for start in sorted(candidates, key=lambda index: abs(base[index].start - anchors[0].start)):
        span = list(range(start, start + len(anchors)))
        if span[-1] < len(base) and all(
            line not in claimed
            and base[line].text == anchor.text
            and abs(base[line].start - anchor.start) <= MATCH_WINDOW
            for line, anchor in zip(span, anchors, strict=True)
        ):
            return span
    return None


def settled(base: Sequence[Cue], edits: Sequence[Edit]) -> list[Edit]:
    """The edits with each moved one that finds its lines as an ordinary edit of them, at the times they have now."""
    if not any(isinstance(edit, MovedEdit) for edit in edits):
        return list(edits)
    claimed: dict[int, int] = {}
    out: list[Edit] = []
    for number, edit in enumerate(edits):
        moved = isinstance(edit, MovedEdit)
        found = _find_moved(base, edit, claimed) if isinstance(edit, MovedEdit) else _find(base, edit.anchors, claimed)
        claimed.update(dict.fromkeys(found or (), number))
        if moved and found is not None:
            by = [base[line].start - anchor.start for line, anchor in zip(found, edit.anchors, strict=True)]
            out.append(Edit(tuple(Anchor.of(base[line]) for line in found), retimed(edit.lines, by)))
        else:
            out.append(edit)
    return out


def retimed(lines: Sequence[Cue], by: Sequence[float]) -> tuple[Cue, ...]:
    """An edit's lines after its anchors moved by `by` seconds each: each line with the anchor of its place, the last
    ending with the last anchor."""
    last, held = len(lines) - 1, len(by) - 1
    return tuple(
        _rounded(
            replace(line, start=line.start + by[min(n, held)], end=line.end + by[held if n == last else min(n, held)])
        )
        for n, line in enumerate(lines)
    )


def _find_moved(base: Sequence[Cue], edit: MovedEdit, claimed: dict[int, int]) -> list[int] | None:
    """The only neighbours with the edit's texts between where they were and where they were moved to; None where there
    are none, or several to choose from."""
    anchors = edit.anchors
    if not anchors:
        return None
    here, there = anchors[0].start, anchors[0].start - edit.moved
    low, high = min(here, there) - _MOVED_WINDOW, max(here, there) + _MOVED_WINDOW
    found = [
        list(range(first, first + len(anchors)))
        for first, cue in enumerate(base[: len(base) - len(anchors) + 1])
        if low <= cue.start <= high
        and all(first + n not in claimed and base[first + n].text == a.text for n, a in enumerate(anchors))
    ]
    return found[0] if len(found) == 1 else None


# ------------------------------------------------------------------------------------------------ line actions

type Change = Callable[[list[Cue]], list[Cue] | None]


def act(edits: Sequence[Edit], layered: Layered, first: int, last: int, change: Change) -> list[Edit] | None:
    """The layer after `change` acts on the laid lines `first` to `last`, taken with the whole of every edit among
    them; None where the change does nothing. The new edit replaces the ones it took, in the place of the first."""
    lines = layered.lines
    if not 0 <= first <= last < len(lines):
        return None
    numbers = {line.edit for line in lines[first : last + 1] if line.edit is not None}
    while first > 0 and lines[first - 1].edit is not None and lines[first - 1].edit in numbers:
        first -= 1
    while last + 1 < len(lines) and lines[last + 1].edit is not None and lines[last + 1].edit in numbers:
        last += 1
    taken = lines[first : last + 1]
    # A deleted line between the ones taken goes into the new edit too, so its anchors stay neighbours.
    between = {at: number for at, number in layered.hidden if first < at <= last}
    anchors: list[Anchor] = []
    gone: set[int] = set(between.values())
    for at, line in enumerate(taken, start=first):
        if at in between:
            anchors += layered.edits[between[at]].anchors
        if line.anchor is not None:
            anchors.append(line.anchor)
        elif line.edit is not None and line.edit not in gone:
            anchors += layered.edits[line.edit].anchors
            gone.add(line.edit)
    before = [line.cue for line in taken]
    after = change(list(before))
    if after is None or after == before:
        return None
    made = Edit(tuple(anchors), tuple(_rounded(cue) for cue in after))
    out: list[Edit] = []
    placed = False
    for number, edit in enumerate(edits):
        if number in gone:
            if not placed:
                placed = True
                if not _as_made(made):
                    out.append(made)
            continue
        out.append(edit)
    if not placed and not _as_made(made):
        out.append(made)
    return out


def revert(edits: Sequence[Edit], number: int) -> list[Edit]:
    """The layer without edit `number`: its lines are as the steps made them again."""
    return [edit for index, edit in enumerate(edits) if index != number]


def _as_made(edit: Edit) -> bool:
    return [Anchor.of(cue) for cue in edit.lines] == list(edit.anchors)


def _rounded(cue: Cue) -> Cue:
    return replace(cue, start=round(cue.start, _TIMES), end=round(cue.end, _TIMES))


def edit_text(text: str) -> Change:
    def change(cues: list[Cue]) -> list[Cue] | None:
        if len(cues) != 1:
            return None
        text_kept = text.strip()
        return [] if not text_kept else [replace(cues[0], text=text_kept)]

    return change


def delete(cues: list[Cue]) -> list[Cue] | None:
    return []


def move_end(by: float, following: Cue | None, gap: float = GAP) -> Change:
    """The end later or earlier by `by` seconds: later stops at the next start less `gap`, earlier at `SHORTEST`."""

    def change(cues: list[Cue]) -> list[Cue] | None:
        (cue,) = cues
        end = cue.end + by
        if following is not None:
            end = min(end, max(cue.end, following.start - gap))
        end = max(end, min(cue.end, cue.start + SHORTEST))
        return [replace(cue, end=end)] if abs(end - cue.end) > 1e-9 else None

    return change


def move_start(by: float, preceding: Cue | None, gap: float = GAP) -> Change:
    """The start earlier or later by `by` seconds: earlier stops at the previous end plus `gap`, later at
    `SHORTEST` before the end."""

    def change(cues: list[Cue]) -> list[Cue] | None:
        (cue,) = cues
        start = cue.start + by
        if preceding is not None:
            start = max(start, min(cue.start, preceding.end + gap))
        start = max(0.0, min(start, max(cue.start, cue.end - SHORTEST)))
        return [replace(cue, start=start)] if abs(start - cue.start) > 1e-9 else None

    return change


def merge(cues: list[Cue]) -> list[Cue] | None:
    """Two lines as one: the first's start, the second's end, the texts on two lines."""
    if len(cues) != 2:
        return None
    one, two = cues
    return [Cue(one.start, two.end, f"{one.text}\n{two.text}", one.style)]


def split(at: int, gap: float = GAP) -> Change:
    """The line in two at character `at`: the time shared by characters, `gap` kept between them."""

    def change(cues: list[Cue]) -> list[Cue] | None:
        (cue,) = cues
        head, tail = cue.text[:at].strip(), cue.text[at:].strip()
        if not head or not tail:
            return None
        share = len(head) / (len(head) + len(tail))
        room = max(cue.end - cue.start - gap, 0.0)
        middle = cue.start + room * share
        return [replace(cue, end=middle, text=head), replace(cue, start=middle + gap, text=tail)]

    return change


def words_to_next(at: int) -> Change:
    """The words after character `at` go to the start of the next line; both lines keep their times. A line left
    with no words goes."""

    def change(cues: list[Cue]) -> list[Cue] | None:
        if len(cues) != 2:
            return None
        one, two = cues
        head, tail = one.text[:at].strip(), one.text[at:].strip()
        if not tail:
            return None
        moved = replace(two, text=_joined(tail, two.text))
        return [replace(one, text=head), moved] if head else [moved]

    return change


def words_to_previous(at: int) -> Change:
    """The words before character `at` go to the end of the line before; both lines keep their times. A line left
    with no words goes."""

    def change(cues: list[Cue]) -> list[Cue] | None:
        if len(cues) != 2:
            return None
        one, two = cues
        head, tail = two.text[:at].strip(), two.text[at:].strip()
        if not head:
            return None
        moved = replace(one, text=_joined(one.text, head))
        return [moved, replace(two, text=tail)] if tail else [moved]

    return change


def _joined(first: str, second: str) -> str:
    """Two texts as one, a space between them unless one ends or starts a line."""
    return first + ("" if first.endswith("\n") or second.startswith("\n") else " ") + second
