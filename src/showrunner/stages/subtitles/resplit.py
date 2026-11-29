"""Re-split by timing: a subtitle's own words moved onto the reference's cues, so a translation with bad timing or badly
split lines takes the original's timing and line breaks.

The words are laid onto the reference's cues as an ordered whole: every way of cutting the words into one run per cue,
in order, is weighed at once (dynamic programming over words and cues), and the cheapest wins. A run costs for its words
lying far from the cue in the synced time, for a length unlike what the reference says over the cue (a cue cannot hold
much more or much less text than its own), for a cue left without words, and for a cut inside a sentence, where the
reference ends one, less at a comma, a line break or before another speaker. So a line a cue late still lands where its
length fits, and a line of two sentences is cut at its sentence end onto two cues. A word never moves further than
`LONGEST_MOVE` from its synced time, beyond the cues its line overlaps; where the sync is further off, the line stays on
those. A line no reference cue overlaps keeps its own timing and text, and no word moves across it. No word is added,
dropped or moved: only where the cuts fall changes. The AI way moves only those cuts, within a window of reference cues
(`Layout.with_counts`).

Pure and offline: the same files give the same result.
"""

from __future__ import annotations

import math
import re
from bisect import bisect_left, bisect_right
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, fields, replace
from itertools import accumulate, pairwise

from showrunner.core.cue import Cue
from showrunner.stages.subtitles.sounds import sound_only, without_sounds
from showrunner.tools.sync import Setting, SettingKind

# The pull towards punctuation each choice of its setting gives, as a factor on what a cut there saves.
PULLS = {"weak": 0.5, "normal": 1.0, "strong": 1.5}
# Raised when the same files and settings give another re-split, so a kept result made the old way is not reused.
REVISION = 5
# Seconds a word may land from where the sync puts it, beyond the cues its line overlaps: a sync measured right overall
# was still a cue off locally, and further than this the text is more likely another line's.
LONGEST_MOVE = 2.5
# The costs the ordered pass weighs, measured on real files. A run's length against the reference cue's, scaled to the
# subtitle's own length: the square of how far it lies off, over this spread, which grows with the cue's length.
_SPREAD = 3.0
_EMPTY = 1.5  # a reference cue left without words: a translation leaves few lines out
_INSIDE = 3.0  # a cut inside a sentence
# What a cut saves, as a share of `_INSIDE`: before another speaker or after a sentence end, after a comma, and at a
# line break of the subtitle's own cue, where its translator already split the text.
_ENDED, _COMMA, _BREAK = 1.0, 0.5, 0.67
_LATE = 2.0  # a cut inside a sentence where the reference cue ends one
_TIME = 1.0  # a word's seconds off its cue, over the cue's expected length in characters
_SENTENCES = 0.5  # each sentence more or fewer than the reference cue ends
# The prefix of the timing's settings, which re-split with AI starts from and so uses too, and of the AI way's own.
TIMING, AI = "timing", "ai"
# The AI way's own setting: the reference cues the model sees at a time; empty is translation's window in Settings.
AI_WINDOW = "window"
_AI_WINDOW_RANGE = (2, 200)


@dataclass(frozen=True, slots=True)
class Tuning:
    """The values re-split by timing works with; the defaults are the ones measured on real files."""

    # A text longer than this goes on two lines whatever the reference cue has: a longer line does not fit most screens.
    longest_line: int = field(default=42, metadata={"range": (20, 80)})
    # A text longer than this goes on two lines where the reference cue has two or more; a short one stays on one.
    two_lines_from: int = field(default=24, metadata={"range": (0, 80)})
    # An overlap shorter than this, and shorter than half of the shorter of the two, is a sync's error at a cue's edge,
    # not the line being said over that cue; it counts only where the line overlaps nothing else.
    smallest_overlap: float = field(default=0.3, metadata={"range": (0.0, 2.0)})
    punctuation: str = field(default="normal", metadata={"choices": tuple(PULLS)})

    @classmethod
    def read(cls, settings: Mapping[str, str]) -> Tuning:
        """The values among `settings` under `timing.`; one missing, or one that cannot be taken, is its default."""
        given: dict[str, object] = {}
        for item in fields(cls):
            text = settings.get(f"{TIMING}.{item.name}", "")
            if text and accepts(f"{TIMING}.{item.name}", text):
                given[item.name] = text if item.type == "str" else _number(str(item.type), text)
        return cls(**given)  # type: ignore[arg-type]


def resplit_settings() -> list[tuple[str, Setting]]:
    """Every setting of re-split under its full key, the timing's first and the AI way's last."""
    found = []
    for item in fields(Tuning):
        choices = item.metadata.get("choices")
        kind = SettingKind.CHOICE if choices else SettingKind.NUMBER
        # A choice's empty value is its default, so the default is not among the others.
        others = tuple(choice for choice in choices if choice != item.default) if choices else ()
        found.append((f"{TIMING}.{item.name}", Setting(item.name, kind, str(item.default), others)))
    found.append((f"{AI}.{AI_WINDOW}", Setting(AI_WINDOW, SettingKind.NUMBER, "")))
    return found


def accepts(key: str, text: str) -> bool:
    """Whether `text` can be the value of the setting under `key`: empty, one of its choices, or a number in its
    range."""
    if not text:
        return True
    way, _, name = key.partition(".")
    if way == AI:
        return name == AI_WINDOW and _in_range("int", text, _AI_WINDOW_RANGE)
    item = next((item for item in fields(Tuning) if item.name == name), None) if way == TIMING else None
    if item is None:
        return False
    if "choices" in item.metadata:
        return text in item.metadata["choices"]
    return _in_range(str(item.type), text, item.metadata["range"])


def _in_range(kind: str, text: str, bounds: tuple[float, float]) -> bool:
    try:
        value = _number(kind, text)
    except ValueError:
        return False
    return bounds[0] <= value <= bounds[1]


def _number(kind: str, text: str) -> float:
    return int(text) if kind == "int" else float(text)


_OVERRIDE = re.compile(r"\{[^}]*\}")
_TAG = re.compile(r"\\an(\d)|\\([ibu])(\d)")
_CLOSING = "\"'»”’)]"  # noqa: RUF001
# The marks a speaker's line opens with: a hyphen, or an en or em dash as many translations use.
_DASHES = ("-", "–", "—")  # noqa: RUF001
_SENTENCE_ENDS = (".", "!", "?", "…")


@dataclass(frozen=True, slots=True)
class Unit:
    """One cue of the result, in the order of the words: a reference cue with the words given to it, or a line that
    overlaps none, kept as it is."""

    start: float
    end: float
    first: int  # the first of its words in `Layout.words`
    count: int
    slot: int | None  # the reference cue, in `Layout.reference`; None for a line kept as it is
    style: str = ""
    text: str = ""  # a kept line's own text
    # A cue left empty: the line before it is said over it, so the cue before may take its time. A cue with words: the
    # line of its first word is said over the cue before, so it may take that cue's time where that cue is empty.
    joined: bool = False


@dataclass(frozen=True, slots=True)
class Layout:
    words: tuple[str, ...]  # every word of the subtitle in order, with the markup it carries
    # Per word: the markup a cue that starts at it opens, so an italic line cut in two stays italic in both.
    carry: tuple[str, ...]
    units: tuple[Unit, ...]
    reference: tuple[Cue, ...]  # the reference's cues with a length, by time
    tuning: Tuning = Tuning()

    def slots(self) -> list[Cue]:
        """The reference cues given words, in order, each with its words: what the AI way redistributes."""
        return [
            Cue(unit.start, unit.end, " ".join(self.words[unit.first : unit.first + unit.count]))
            for unit in self.units
            if unit.slot is not None
        ]

    def slot_references(self) -> list[Cue]:
        """The reference cue of each slot, in the order of `slots`."""
        return [self.reference[unit.slot] for unit in self.units if unit.slot is not None]

    def barriers(self) -> frozenset[int]:
        """The slots a kept line comes before: no word may move across one, since the kept line's words lie between."""
        found, slot, kept = set(), 0, False
        for unit in self.units:
            if unit.slot is None:
                kept = True
            else:
                if kept:
                    found.add(slot)
                slot, kept = slot + 1, False
        return frozenset(found)

    def with_counts(self, counts: Sequence[int]) -> Layout:
        """The same layout with another number of words in each slot, in order. Raises `ValueError` where the counts do
        not hold every word between two kept lines."""
        slots = iter(counts)
        units, first = [], 0
        for unit in self.units:
            count = unit.count if unit.slot is None else next(slots)
            if unit.slot is None and first != unit.first:
                raise ValueError(f"a kept line starts at word {first}, not {unit.first}")
            units.append(replace(unit, first=first, count=count))
            first += count
        if first != len(self.words) or next(slots, None) is not None:
            raise ValueError(f"{first} words placed of {len(self.words)}")
        return replace(self, units=tuple(units))

    def cues(self) -> list[Cue]:
        """The result: each slot with its words on the reference cue's lines, each kept line as it was. A slot left
        without words lends its time to the slot before it, or else after it, given to the same line; one with neither
        is dropped."""
        found: list[Cue] = []
        extends = False  # the last cue found is a slot's, which the next slot of its line may lengthen
        lent: float | None = None  # the start empty slots leave to the next slot of their line
        for index, unit in enumerate(self.units):
            if unit.slot is None:
                found.append(Cue(unit.start, unit.end, unit.text, unit.style))
                extends, lent = False, None
            elif unit.count == 0:
                if unit.joined and extends:
                    found[-1] = replace(found[-1], end=max(found[-1].end, unit.end))
                elif index + 1 < len(self.units) and self.units[index + 1].joined:
                    lent, extends = unit.start if lent is None else lent, False
                else:
                    lent, extends = None, False
            else:
                words = self.words[unit.first : unit.first + unit.count]
                lines = self.reference[unit.slot].text.count("\n") + 1
                start = min(unit.start, lent) if lent is not None and unit.joined else unit.start
                found.append(
                    Cue(start, unit.end, self.carry[unit.first] + _lines(words, lines, self.tuning), unit.style)
                )
                extends, lent = True, None
        return found


def by_timing(
    lines: Sequence[Cue], reference: Sequence[Cue], tuning: Tuning = Tuning(), keep_sounds: bool = True
) -> Layout:
    """The words of `lines` laid onto the cues of `reference` (see the module's description). Unless `keep_sounds`, the
    reference's sound descriptions take no words and a line that is only one keeps its own timing."""
    spoken = reference if keep_sounds else without_sounds(reference)
    refs = tuple(sorted((cue for cue in spoken if cue.end > cue.start), key=lambda cue: (cue.start, cue.end)))
    words: list[str] = []
    carry: list[str] = []
    units: list[Unit] = []
    run: list[_Said] = []  # the lines since the last one kept with its own timing
    floor = 0  # the first reference cue a line may still be given; the last one given may be shared
    given = -1  # the last reference cue given words
    for line in lines:
        tokens = _tokens(line.text)
        if not tokens:
            continue  # a line of no words, only markup or nothing, has nothing to move
        span = None if not keep_sounds and sound_only(line.text) else _span(line, refs, tuning.smallest_overlap)
        # A line said only over cues an earlier line was given past (lines out of order, or overlapping speakers) keeps
        # its own timing rather than taking a cue it is not said over.
        span = (max(span[0], floor), span[1]) if span is not None and span[1] >= floor else None
        if span is None:
            units += _align(run, words, refs, tuning)
            run = []
            units.append(Unit(line.start, line.end, len(words), len(tokens), None, line.style, line.text))
            words += [word for word, _ in tokens]
            carry += [mark for _, mark in tokens]
            # The kept line lies between: the next line starts after the last cue given so far.
            floor = given + 1
            continue
        run.append(_Said(line, len(words), len(tokens), *span))
        words += [word for word, _ in tokens]
        carry += [mark for _, mark in tokens]
        floor = given = span[1]
    units += _align(run, words, refs, tuning)
    return Layout(tuple(words), tuple(carry), tuple(units), refs, tuning)


@dataclass(frozen=True, slots=True)
class _Said:
    """A line laid onto the reference: its words in `Layout.words` and the reference cues it is said over."""

    line: Cue
    first: int
    count: int
    low: int
    high: int


def _align(run: Sequence[_Said], words: Sequence[str], refs: Sequence[Cue], tuning: Tuning) -> list[Unit]:
    """The words of `run` laid onto every reference cue from its first line's first to its last line's last, one unit
    per cue in order, by the cheapest way of cutting them (the costs above)."""
    if not run:
        return []
    first, cues = run[0].first, range(run[0].low, run[-1].high + 1)
    plain, times, opens, breaks, reach = [], [], [], [], []
    for said in run:
        own = [" ".join(plain_words(word)) for word in words[said.first : said.first + said.count]]
        rows = set(accumulate(len(plain_words(row)) for row in said.line.text.split("\n")))
        total, at = sum(len(word) + 1 for word in own), 0
        for index, word in enumerate(own):
            # Where in the line's time the word is said, by its place in the line's text.
            times.append(said.line.start + (at + (len(word) + 1) / 2) / total * (said.line.end - said.line.start))
            at += len(word) + 1
            plain.append(word)
            opens.append(index == 0)
            breaks.append(index in rows)
            reach.append((said.low - cues.start, said.high - cues.start))
    count = len(plain)
    # The words each cue may take, as a range of them: those said within the longest move of it, and every word of a
    # line said over it, so that each line's words on its own cues are always one way through.
    low, high = [count] * len(cues), [0] * len(cues)
    starts = [refs[cue].start for cue in cues]
    longest = max(refs[cue].end - refs[cue].start for cue in cues)
    for index, (time, (near, far)) in enumerate(zip(times, reach, strict=True)):
        nearby = range(bisect_left(starts, time - LONGEST_MOVE - longest), bisect_right(starts, time + LONGEST_MOVE))
        for cue in (*range(near, far + 1), *nearby):
            if near <= cue <= far or _apart(time, refs[cues[cue]]) <= LONGEST_MOVE:
                low[cue], high[cue] = min(low[cue], index), max(high[cue], index + 1)
    before = [0, *accumulate(len(word) + 1 for word in plain)]
    stops = [0, *accumulate(word.rstrip(_CLOSING).endswith(_SENTENCE_ENDS) for word in plain)]
    lengths = [len(" ".join(plain_words(refs[cue].text))) for cue in cues]
    ratio = before[-1] / max(1, sum(length + 1 for length in lengths))
    pull = PULLS[tuning.punctuation]
    cut = [_cut_cost(plain, index, opens[index], breaks[index], pull) if index else 0.0 for index in range(count)]
    # The fewest and most words placed after each cue: the words later cues cannot take, and those earlier ones can.
    least = list(accumulate(reversed(low), min, initial=count))[-2::-1]
    most = list(accumulate(high, max))
    costs: list[dict[int, tuple[float, int]]] = []  # per cue: words placed after it -> the cheapest cost, and from
    previous: dict[int, tuple[float, int]] = {0: (0.0, 0)}
    for cue, ref in enumerate(refs[cue] for cue in cues):
        expected = ratio * lengths[cue]
        spread = math.sqrt(_SPREAD * max(lengths[cue], 1))
        ends = _ends_sentence(ref.text)
        said = _sentences(ref.text)
        # A word's cost on this cue, summed: its seconds off the cue, weighed by its length.
        off = [0.0, *accumulate(_apart(times[at], ref) * (len(plain[at]) + 1) for at in range(low[cue], high[cue]))]
        found: dict[int, tuple[float, int]] = {}
        for end in range(least[cue], most[cue] + 1):
            options = []
            if end in previous:
                options.append((previous[end][0] + (expected / spread) ** 2 / 2 + _EMPTY, end))
            if low[cue] < end <= high[cue]:
                late = _LATE if ends and end < count and cut[end] > 0 else 0.0
                for start in range(low[cue], end):
                    if start not in previous:
                        continue
                    size = before[end] - before[start] - 1
                    timing = (off[end - low[cue]] - off[start - low[cue]]) / max(1.0, expected)
                    cost = ((size - expected) / spread) ** 2 / 2 + _TIME * timing + late + cut[start]
                    cost += _SENTENCES * abs(stops[end] - stops[start] - said)
                    options.append((previous[start][0] + cost, start))
            if options:
                found[end] = min(options)
        costs.append(found)
        previous = found
    units, end = [], count
    for cue in reversed(range(len(cues))):
        start = costs[cue][end][1]
        units.append((cue, start, end - start))
        end = start
    lines = [said.line for said in run for _ in range(said.count)]
    found = []
    for cue, start, size in reversed(units):
        ref = refs[cues[cue]]
        if size:
            joined = cue > 0 and _said_over(lines[start], refs[cues[cue - 1]], tuning.smallest_overlap)
        else:
            joined = start > 0 and _said_over(lines[start - 1], ref, tuning.smallest_overlap)
        found.append(
            Unit(ref.start, ref.end, first + start, size, cues[cue], lines[min(start, count - 1)].style, joined=joined)
        )
    return found


def _cut_cost(plain: Sequence[str], at: int, opens: bool, breaks: bool, pull: float) -> float:
    """What a cut before word `at` costs: nothing between two lines, `_INSIDE` inside a sentence, less what the
    punctuation or a line break there saves, times the pull."""
    previous = plain[at - 1].rstrip(_CLOSING)
    if plain[at].startswith(_DASHES) or previous.endswith(_SENTENCE_ENDS):
        saved = _ENDED
    elif previous.endswith((",", ";", ":")):
        saved = _COMMA
    else:
        saved = _BREAK if breaks else 0.0
    cost = _INSIDE * (1 - pull * saved)
    return min(cost, 0.0) if opens else cost


def _apart(time: float, cue: Cue) -> float:
    return max(0.0, cue.start - time, time - cue.end)


def _sentences(text: str) -> int:
    return sum(word.rstrip(_CLOSING).endswith(_SENTENCE_ENDS) for word in plain_words(text))


def _ends_sentence(text: str) -> bool:
    return " ".join(plain_words(text)).rstrip(_CLOSING).endswith(_SENTENCE_ENDS)


def plain_words(text: str) -> list[str]:
    """The words of a cue's text without its markup: what re-split must keep, each once and in order."""
    return [word for word in (_OVERRIDE.sub("", token) for token in text.split()) if word]


def _span(line: Cue, refs: Sequence[Cue], smallest: float) -> tuple[int, int] | None:
    """The first and last reference cue the line is said over; None where it overlaps none."""
    overlaps = [(index, amount) for index, ref in enumerate(refs) if (amount := _overlap(line, ref)) > 0]
    if not overlaps:
        return None
    said = [index for index, _ in overlaps if _said_over(line, refs[index], smallest)]
    if not said:
        said = [max(overlaps, key=lambda found: found[1])[0]]
    return min(said), max(said)


def _said_over(line: Cue, ref: Cue, smallest: float) -> bool:
    """Whether the line is said over the cue: an overlap shorter than `smallest`, and than half of the shorter of the
    two, is a sync's error at the cue's edge."""
    return _overlap(line, ref) >= max(1e-9, min(smallest, min(line.end - line.start, ref.end - ref.start) / 2))


def _overlap(a: Cue, b: Cue) -> float:
    return max(0.0, min(a.end, b.end) - max(a.start, b.start))


def _tokens(text: str) -> list[tuple[str, str]]:
    """The words of a line, each with the markup a cue starting at it opens. Markup standing apart from any word goes
    with the next word, or the last one at the end, so every word cut keeps it."""
    tokens: list[str] = []
    waiting = ""
    for token in text.split():
        if not _OVERRIDE.sub("", token):
            waiting += token
        else:
            tokens.append(waiting + token)
            waiting = ""
    if waiting and tokens:
        tokens[-1] += waiting
    found: list[tuple[str, str]] = []
    flags: dict[str, bool] = {}
    position = ""
    for index, token in enumerate(tokens):
        opened = "".join(f"\\{flag}1" for flag, on in sorted(flags.items()) if on)
        mark = "{" + position + opened + "}" if index and (position or opened) else ""
        found.append((token, mark))
        for block in _OVERRIDE.findall(token):
            for tag in _TAG.finditer(block):
                if tag.group(1) is not None:
                    position = f"\\an{tag.group(1)}"
                else:
                    flags[tag.group(2)] = tag.group(3) != "0"
    return found


def _lines(words: Sequence[str], wanted: int, tuning: Tuning) -> str:
    """The words on the lines of a reference cue that has `wanted`: one line per speaker where the text starts with a
    speaker's dash, else two balanced lines for a long text on a cue of two, else one."""
    plain = [" ".join(plain_words(word)) for word in words]
    # A dash opens a speaker's line where the text starts with one or a sentence ends before it: the text can start
    # mid-sentence, the first speaker's dash left on the cue before.
    opened = bool(plain) and plain[0].startswith(_DASHES)
    starts = [
        index
        for index in range(1, len(words))
        if plain[index].startswith(_DASHES) and (opened or plain[index - 1].rstrip(_CLOSING).endswith(_SENTENCE_ENDS))
    ]
    if starts:
        bounds = [0, *starts, len(words)]
        return "\n".join(" ".join(words[a:b]) for a, b in pairwise(bounds))
    length = sum(len(word) for word in plain) + len(plain) - 1
    if len(words) < 2 or not (length > tuning.longest_line or (wanted > 1 and length > tuning.two_lines_from)):
        return " ".join(words)
    before = [0, *accumulate(len(word) + 1 for word in plain)]
    at = min(range(1, len(words)), key=lambda cut: abs(before[cut] - (length + 1 - before[cut])))
    return " ".join(words[:at]) + "\n" + " ".join(words[at:])
