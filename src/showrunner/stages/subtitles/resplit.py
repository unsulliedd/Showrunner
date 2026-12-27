"""Re-split by timing: a subtitle's own words moved onto the reference's cues, so a translation with bad timing or badly
split lines takes the original's timing and line breaks.

The words are laid onto the reference's cues as an ordered whole: every way of cutting the words into one run per cue,
in order, is weighed at once (dynamic programming over words and cues), and the cheapest wins. A run costs for its words
lying far from the cue in the synced time, for a length unlike what the reference says over the cue (a cue cannot hold
much more or much less text than its own), for a cue left without words, and for a cut inside a sentence, where the
reference ends one, less at a comma, a line break or before another speaker. In the subtitle an ellipsis ends no
sentence: a line that starts with one, or follows one, continues the line before it, unless the reference cue trails off
on one there too. A reference cue of no words, such
as a mumble, expects none and costs nothing empty, unless the words laid on it without that rule are whole sentences. So
a line a cue late still lands where its length fits, and a line of two sentences is cut at its sentence end onto two
cues. A word never moves further than `LONGEST_MOVE` from its synced time, beyond the cues its line overlaps; where the
sync is further off, the line stays on those. A line no reference cue overlaps keeps its own timing and text, and no
word moves across it. No word is added, dropped or moved: only where the cuts fall changes, and where the two halves of
a sentence cut on ellipses ("a part..." / "...of it.") meet on one cue, those two ellipses go (`unmarked` reads words
without them). The AI way moves only those cuts, within a window of reference cues (`Layout.with_counts`).

With a meaning model, the subtitle's words are cut into pieces (its sentences, speakers and lines), and each piece is
paired with the reference cue, or two, that says the same thing, keeping both in order; a word laid on another cue costs
more. So a piece no longer slides onto a cue the translation has no line for, such as an aside or a song line left out,
nor shifts the lines after it a cue late.

A translation whose sentences run in another order, Turkish above all, has no good place to cut where the reference
does: "Let's get out | of here." is "Buradan gidelim.", and a word on each cue tears it. With `Phrases`, which says how
tightly each word holds to the one before it, a cut inside a sentence costs by that, so it falls between two phrases,
and a line may be said over up to `_CHAIN` cues of one sentence of the reference as a whole, shown from the first's
start to the last's end, where no good cut lies between. The rows of a line are cut the same way.

A line ends with its last cue, and then where it is heard: with a voice map, at the end of its voice where that comes
soon after, and not over a run of cues the translation left without words, such as a song; with or without one, held
over a short pause inside a sentence the next line goes on with.

Pure and offline: the same files give the same result.
"""

from __future__ import annotations

import math
import re
import unicodedata
from bisect import bisect_left, bisect_right
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, fields, replace
from itertools import accumulate, pairwise

from showrunner.core.cue import Cue
from showrunner.stages.subtitles.anchors import Embed, align, scores, text_of
from showrunner.stages.subtitles.options import HEARD_OFF, HEARD_USE
from showrunner.stages.subtitles.quality import characters
from showrunner.stages.subtitles.sounds import beside_descriptions, sound_only, without_sounds
from showrunner.stages.subtitles.starts import FRAME
from showrunner.stages.subtitles.timing import Timing
from showrunner.tools.sync import Setting, SettingKind

# The pull towards punctuation each choice of its setting gives, as a factor on what a cut there saves.
PULLS = {"weak": 0.5, "normal": 1.0, "strong": 1.5}
# Raised when the same files and settings give another re-split, so a kept result made the old way is not reused.
REVISION = 13
# Measured on real files, for the ends: a line within this of the next is chained to it, as a disc's cues are (0.12 s
# apart), and its end stays; a voice that stops within `REACH` after a line's end is the line's own, one that goes on
# longer is another's or a song; a gap of at most `SHORT_GAP` inside a sentence is a pause, which the line is held over;
# a line stays `HOLD` past the last voice heard in it, as hand-timed lines do, so it does not vanish with the voice.
CHAINED = 0.25
REACH = 0.6
SHORT_GAP = 2.0
HOLD = 0.3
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
# A word laid on a cue other than the one its piece is paired with by meaning: a third of a cut inside a sentence, so a
# pair moves words where length and time leave the choice close, and a wrong pair is outvoted.
_PAIRED = 1.0
# The costs of `Phrases`, set on invented Turkish sentences and not yet on real files. A cut inside a sentence costs its
# price times this much where its word does not hold to the one before it, and this much more where it holds fully.
_LOOSE, _TIGHT = 0.2, 3.0
# A line said over a chain of the reference's cues as a whole: what each cue after the first costs, more than a cut
# between two phrases and less than one inside a phrase, so a line is shown whole only where no good cut lies in it; the
# most cues; the longest pause between two; and the longest time the line may stay on screen.
_CHAINED_CUE = 4.0
_CHAIN = 3
_CHAIN_PAUSE = 1.0
_CHAIN_LENGTH = 7.0
# A sentence without an end for this many words, as in a subtitle without punctuation, is read line by line.
_LONGEST_SENTENCE = 30
# The rows of a line cut by phrases: a character past the longest line, how uneven the rows are (squared), and a first
# row longer than the second. A word alone on the second row holds at least this tightly. A text that fits one row stays
# on it where every cut tears a phrase: the word after it holds more tightly than `_TORN`.
_OVER, _UNEVEN, _TOP_HEAVY = 4.0, 0.6, 0.1
_ALONE = 0.85
_TORN = 0.45
# The prefix of the timing's settings, which re-split with AI starts from and so uses too, and of the AI way's own.
TIMING, AI = "timing", "ai"
# The AI way's own setting: the reference cues the model sees at a time; empty is translation's window in Settings.
AI_WINDOW = "window"
_AI_WINDOW_RANGE = (2, 200)

# How tightly each word of a sentence, given without markup, holds to the one before it, from 0 (a good place to cut) to
# 1 (never cut there). See `phrases`.
type Phrases = Callable[[Sequence[str]], Sequence[float]]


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
    # Whether the lines start on the words heard in the video (`HEARD`); the job, not the layout, acts on it.
    heard: str = field(default=HEARD_USE, metadata={"choices": (HEARD_USE, HEARD_OFF)})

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
# An ellipsis that ends a word before its closing markup, and one that opens a word after its opening markup.
_TRAILING = re.compile(r"(?:\.{3,}|…)((?:\{[^}]*\})*)$")
_LEADING = re.compile(r"^((?:\{[^}]*\})*)(?:\.{3,}|…)")
_EDGES = re.compile(r"^(?:\.{3,}|…)|(?:\.{3,}|…)$")
_TAG = re.compile(r"\\an(\d)|\\([ibu])(\d)")
_CLOSING = "\"'»”’)]"  # noqa: RUF001
# The marks a speaker's line opens with: a hyphen, or an en or em dash as many translations use.
_DASHES = ("-", "–", "—")  # noqa: RUF001
_SENTENCE_ENDS = (".", "!", "?", "…")
# The marks of a line that is sung: a song goes line by line, whatever its punctuation.
_NOTES = ("♪", "♫")
# The marks of a sentence trailing off or taken up again, which end none.
_ELLIPSIS = ("...", "…")
_LETTERS = re.compile(r"[^\W\d_]+")
# The scripts whose vowels are known; a word in any other is not judged.
_JUDGED = ("LATIN", "CYRILLIC", "GREEK")
# shortcut: words written with a syllabic consonant (Czech "krk") count as no words; add vowels or a language check if
# a reference in such a language shows it.
_VOWELS = frozenset("aeiouyæœøıəаеиоуыэюяієъαεηιουω")  # noqa: RUF001
# Written without a vowel yet said or read as words, each with its repeated letters taken once.
_VOWELLESS = frozenset({"sh", "pst", "mr", "mrs", "dr", "st", "jr", "sr", "vs"})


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
    # A cue without words that the line before it is said over as a whole, so it ends with this cue (`_CHAIN`).
    chained: bool = False


@dataclass(frozen=True, slots=True)
class Layout:
    words: tuple[str, ...]  # every word of the subtitle in order, with the markup it carries
    # Per word: the markup a cue that starts at it opens, so an italic line cut in two stays italic in both.
    carry: tuple[str, ...]
    units: tuple[Unit, ...]
    reference: tuple[Cue, ...]  # the reference's cues with a length, by time
    tuning: Tuning = Tuning()
    # Per word, how tightly it holds to the one before (`Phrases`); empty where that is not known.
    held: tuple[float, ...] = ()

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

    def cues(self, voice: bytes | None = None, timing: Timing = Timing()) -> list[Cue]:  # noqa: B008
        """The result: each slot with its words on the reference cue's lines, each kept line as it was. A slot left
        without words lends its time to the slot before it, or else after it, given to the same line; one with neither
        is dropped. The ends then follow `_ended_at`, with the voice map `voice` where there is one (a mark per
        `FRAME`, 1 where a voice is heard) and the place's `timing`."""
        found: list[Cue] = []
        own: list[float | None] = []  # per cue found, a slot's end before any lent time; None for a kept line
        into_run: list[bool] = []  # per cue found, whether it took the time of an empty cue that more empty cues follow
        worded = {unit.slot for unit in self.units if unit.slot is not None and (unit.count or unit.chained)}
        extends = False  # the last cue found is a slot's, which the next slot of its line may lengthen
        lent: float | None = None  # the start empty slots leave to the next slot of their line
        for index, unit in enumerate(self.units):
            if unit.slot is None:
                found.append(Cue(unit.start, unit.end, unit.text, unit.style))
                own.append(None)
                into_run.append(False)
                extends, lent = False, None
            elif unit.count == 0 and unit.chained:
                found[-1], own[-1] = replace(found[-1], end=unit.end), unit.end
            elif unit.count == 0:
                if unit.joined and extends:
                    found[-1] = replace(found[-1], end=max(found[-1].end, unit.end))
                    following = unit.slot + 1
                    into_run[-1] |= following < len(self.reference) and following not in worded
                elif index + 1 < len(self.units) and self.units[index + 1].joined:
                    lent, extends = unit.start if lent is None else lent, False
                else:
                    lent, extends = None, False
            else:
                last = unit.first + unit.count
                words = _joined(self.words[unit.first : last])
                lines = self.reference[unit.slot].text.count("\n") + 1
                start = min(unit.start, lent) if lent is not None and unit.joined else unit.start
                text = _lines(words, lines, self.tuning, self.held[unit.first : last])
                found.append(Cue(start, unit.end, self.carry[unit.first] + text, unit.style))
                own.append(unit.end)
                into_run.append(False)
                extends, lent = True, None
        return _ended_at(found, own, into_run, voice, timing)


def _ended_at(
    cues: Sequence[Cue], own: Sequence[float | None], into_run: Sequence[bool], voice: bytes | None, timing: Timing
) -> list[Cue]:
    """The cues with their ends moved: a line that took the time of a run of empty cues (lyrics left out) ends at its
    own cue again, where the voice map tells its voice from the song; a line still more than `CHAINED` before the next
    ends where its voice stops within `REACH`, and a line whose sentence the next line goes on with, its voice apart
    from it by at most `SHORT_GAP` (its end, without a voice map), is held to it; a line still more than `CHAINED`
    before the next then stays at least `HOLD` past the last voice heard in it. No end moves past the next line's start
    less the place's gap, nor earlier than the place's shortest and fastest need. A kept line keeps its own timing."""
    shortest, fastest = timing.limits
    found = list(cues)
    for index, (cue, before) in enumerate(zip(cues, own, strict=True)):
        if before is None:
            continue
        end = cue.end
        if voice is not None and into_run[index]:
            needed = max(shortest, characters(cue.text) / fastest)
            end = min(cue.end, max(before, cue.start + needed))
        following = cues[index + 1] if index + 1 < len(cues) else None
        if following is not None and following.start - end > CHAINED:
            room = following.start - timing.kept
            heard = _voice_end(voice, end) if voice is not None else None
            if heard is not None and heard <= end + REACH:
                end = max(end, min(heard, room))
            # The pause is the one heard, from where the line's voice stops; the place's gap only places the end.
            paused = (
                following.start - max(end, heard or 0.0) <= SHORT_GAP if voice is not None else room <= end + SHORT_GAP
            )
            if own[index + 1] is not None and _continues(cue.text, following.text) and end < room and paused:
                end = room
            last = _last_voice(voice, cue.start, end) if voice is not None and not into_run[index] else None
            if last is not None and following.start - end > CHAINED:
                end = max(end, min(last + HOLD, room))
        if end != cue.end:
            found[index] = replace(cue, end=round(end, 3))
    return found


def _voice_end(voice: bytes, at: float) -> float | None:
    """Where the voice heard just before `at` stops; None where none is heard there."""
    frame = round(at / FRAME) - 1
    if not 0 <= frame < len(voice) or not voice[frame]:
        return None
    stop = voice.find(0, frame)
    return (len(voice) if stop < 0 else stop) * FRAME


def _last_voice(voice: bytes, start: float, end: float) -> float | None:
    """Where the last voice heard from `start` to `end` stops; None where none is heard there."""
    first, last = round(start / FRAME), min(round(end / FRAME), len(voice) - 1)
    frame = voice.rfind(1, first + 1, last + 1)
    return None if frame < 0 else (frame + 1) * FRAME


def _continues(text: str, following: str) -> bool:
    """Whether the next line goes on with the sentence of `text`: `text` ends none, and the next line is no other
    speaker's (a dash, or a capital after a trailing ellipsis, as `_cut_cost` reads one)."""
    words, after = plain_words(text), plain_words(following)
    if not words or not after or after[0].startswith(_DASHES):
        return False
    last = words[-1].rstrip(_CLOSING)
    if last.endswith(_ELLIPSIS):
        return after[0].startswith(_ELLIPSIS) or not _capital(after[0])
    return not _ended(last) and not last.endswith(_DASHES)


def by_timing(
    lines: Sequence[Cue],
    reference: Sequence[Cue],
    tuning: Tuning = Tuning(),
    keep_sounds: bool = True,
    embed: Embed | None = None,
    phrases: Phrases | None = None,
) -> Layout:
    """The words of `lines` laid onto the cues of `reference` (see the module's description). Unless `keep_sounds`, the
    reference's sound descriptions take no words and a line that is only one keeps its own timing. With `embed`, the
    meaning model's vectors of texts, the pieces of the words are paired with the cues that say the same thing. With
    `phrases`, a sentence is cut between its phrases, and a line may be said over a chain of cues as a whole."""
    spoken = reference if keep_sounds else without_sounds(reference)
    refs = tuple(sorted((cue for cue in spoken if cue.end > cue.start), key=lambda cue: (cue.start, cue.end)))
    held = _held(lines, phrases) if phrases is not None else ()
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
            units += _laid(run, words, refs, tuning, embed, held)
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
    units += _laid(run, words, refs, tuning, embed, held)
    return Layout(tuple(words), tuple(carry), tuple(units), refs, tuning, held)


def _held(lines: Sequence[Cue], phrases: Phrases) -> tuple[float, ...]:
    """How tightly every word of the lines holds to the one before it, sentence by sentence."""
    found: list[float] = []
    sentence: list[str] = []
    for line in lines:
        if len(sentence) >= _LONGEST_SENTENCE:
            found += phrases(sentence)
            sentence = []
        for word, _ in _tokens(line.text):
            plain = " ".join(plain_words(word))
            if sentence and (_ended(sentence[-1]) or plain.startswith(_DASHES)):
                found += phrases(sentence)
                sentence = []
            sentence.append(plain)
    return (*found, *(phrases(sentence) if sentence else ()))


@dataclass(frozen=True, slots=True)
class _Said:
    """A line laid onto the reference: its words in `Layout.words` and the reference cues it is said over."""

    line: Cue
    first: int
    count: int
    low: int
    high: int


def _laid(
    run: Sequence[_Said],
    words: Sequence[str],
    refs: Sequence[Cue],
    tuning: Tuning,
    embed: Embed | None = None,
    held: Sequence[float] = (),
) -> list[Unit]:
    """`_align`, with the reference cues of no words expecting none. A first pass takes them as any other cue: one it
    gives whole sentences of a line timed at it stays so, as the translation has words for it. With `embed`, both
    passes weigh the pairs of `_pairs`."""
    if not run:
        return []
    pairs = _pairs(run, words, refs, embed) if embed is not None else None
    quiet = {cue for cue in range(run[0].low, run[-1].high + 1) if wordless(refs[cue].text)}
    if quiet:
        first = _align(run, words, refs, tuning, frozenset(), pairs, held)
        quiet -= {
            unit.slot
            for unit in first
            if unit.slot in quiet and unit.count and _own_sentences(unit, words) and _timed_at(unit, run, tuning)
        }
    return _align(run, words, refs, tuning, frozenset(quiet), pairs, held)


def _pairs(
    run: Sequence[_Said], words: Sequence[str], refs: Sequence[Cue], embed: Embed
) -> list[list[tuple[int, int]]]:
    """Per word of the run, the first and last reference cue of each pair its piece is in. A piece is a sentence, a
    speaker's part or a line of the subtitle; the pieces are paired with the run's cues by meaning as the sync's
    anchors are, in order, either side free to have none, a pair taking two cues or two pieces where those together
    say the same thing."""
    first = run[0].first
    count = run[-1].first + run[-1].count - first
    plain = [" ".join(plain_words(word)) for word in words[first : first + count]]
    opens = {said.first - first for said in run}
    cuts = [at for at in range(1, count) if at in opens or plain[at].startswith(_DASHES) or _ended(plain[at - 1])]
    pieces = list(pairwise([0, *cuts, count]))
    cues = range(run[0].low, run[-1].high + 1)
    texts = [
        text_of(Cue(0.0, 0.0, " ".join(unmarked(word) for word in words[first + a : first + b]))) for a, b in pieces
    ]
    score, kind, _ = scores(texts, [text_of(refs[cue]) for cue in cues], embed)
    found: list[list[tuple[int, int]]] = [[] for _ in range(count)]
    for piece, cue in align(score):
        # Kind 1: the piece says the cue and the next together; kind 2: the piece and the next say the cue.
        a, b = pieces[piece]
        if kind[piece, cue] == 2 and piece + 1 < len(pieces):
            b = pieces[piece + 1][1]
        last = cue + 1 if kind[piece, cue] == 1 and cue + 1 < len(cues) else cue
        for at in range(a, b):
            found[at].append((cues[cue], cues[last]))
    return found


def _own_sentences(unit: Unit, words: Sequence[str]) -> bool:
    """Whether the unit's words are whole sentences: they start one, continuing nothing, and end one."""
    first, last = (" ".join(plain_words(words[at])) for at in (unit.first, unit.first + unit.count - 1))
    before = " ".join(plain_words(words[unit.first - 1])) if unit.first else ""
    return not first.startswith(_ELLIPSIS) and (not before or _ended(before)) and _ended(last)


def _timed_at(unit: Unit, run: Sequence[_Said], tuning: Tuning) -> bool:
    """Whether the line of the unit's first word overlaps the unit's cue or all but touches it, rather than having been
    drawn to it from further off."""
    line = next(said.line for said in run if said.first <= unit.first < said.first + said.count)
    return line.start <= unit.end + tuning.smallest_overlap and line.end >= unit.start - tuning.smallest_overlap


def _align(
    run: Sequence[_Said],
    words: Sequence[str],
    refs: Sequence[Cue],
    tuning: Tuning,
    quiet: frozenset[int],
    pairs: Sequence[Sequence[tuple[int, int]]] | None = None,
    held: Sequence[float] = (),
) -> list[Unit]:
    """The words of `run` laid onto every reference cue from its first line's first to its last line's last, one unit
    per cue in order, by the cheapest way of cutting them (the costs above). The cues in `quiet` expect no words. With
    `pairs` (see `_pairs`), each pair a word is laid outside of costs `_PAIRED`. With `held`, how tightly each word of
    the subtitle holds to the one before, a cut costs by it, and a line may take a chain of cues (`_chain`)."""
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
    stops = [0, *accumulate(_ended(word) for word in plain)]
    lengths = [len(" ".join(plain_words(refs[cue].text))) for cue in cues]
    asked = [0 if cue in quiet else length for cue, length in zip(cues, lengths, strict=True)]
    ratio = before[-1] / max(1, sum(length + 1 for length in asked))
    pull = PULLS[tuning.punctuation]
    cut = [_cut_cost(plain, index, opens[index], breaks[index], pull) if index else 0.0 for index in range(count)]
    # Never dearer than without the reference's ellipsis: a weak pull saves less at a sentence end than a line break.
    shared = [
        min(cost, _cut_cost(plain, at, opens[at], breaks[at], pull, True)) if at else 0.0 for at, cost in enumerate(cut)
    ]
    if held:
        # A cut that saves its whole price, as at a sentence end, stays free, and one between two lines of the subtitle
        # keeps its price: its translator cut there.
        tight = held[first : first + count]
        weight = [1.0 if own else _LOOSE + _TIGHT * by for own, by in zip(opens, tight, strict=True)]
        cut = [cost * by if cost > 0 else cost for cost, by in zip(cut, weight, strict=True)]
        shared = [cost * by if cost > 0 else cost for cost, by in zip(shared, weight, strict=True)]
    # The fewest and most words placed after each cue: the words later cues cannot take, and those earlier ones can.
    least = list(accumulate(reversed(low), min, initial=count))[-2::-1]
    most = list(accumulate(high, max))
    # Per cue: words placed after it -> the cheapest cost, from how many words, and the cues before it in its line.
    costs: list[dict[int, tuple[float, int, int]]] = []
    nothing = {0: (0.0, 0, 0)}
    previous = nothing
    for cue, ref in enumerate(refs[cue] for cue in cues):
        silent = cues[cue] in quiet
        expected = ratio * asked[cue]
        # By the cue's own text even where it expects nothing, so words there stay dear but possible.
        spread = math.sqrt(_SPREAD * max(lengths[cue], 1))
        ends = not silent and _ends_sentence(ref.text)
        trails = not silent and _trails_off(ref.text)
        said = 0 if silent else _sentences(ref.text)
        empty = 0.0 if silent else (expected / spread) ** 2 / 2 + _EMPTY
        # A word's cost on this cue, summed: its seconds off the cue, weighed by its length.
        off = [0.0, *accumulate(_apart(times[at], ref) * (len(plain[at]) + 1) for at in range(low[cue], high[cue]))]
        # The pairs the words are laid outside of on this cue, summed.
        away = [
            0,
            *accumulate(
                sum(not low_cue <= cues[cue] <= high_cue for low_cue, high_cue in pairs[at]) if pairs else 0
                for at in range(low[cue], high[cue])
            ),
        ]
        found: dict[int, tuple[float, int, int]] = {}
        chain = _chain(refs, cues.start, cues[cue], quiet) if held else 0
        for end in range(least[cue], most[cue] + 1):
            options = []
            if end in previous:
                options.append((previous[end][0] + empty, end, 0))
            # Where the cue trails off, a cut after it at an ellipsis is the reference's own: the next cue's words pay
            # for that cut, so the difference is given back here.
            after = shared if trails else cut
            closing = _LATE if ends and end < count and after[end] > 0 else 0.0
            closing += after[end] - cut[end] if end < count else 0.0
            if low[cue] < end <= high[cue]:
                for start in range(low[cue], end):
                    if start not in previous:
                        continue
                    size = before[end] - before[start] - 1
                    timing = (off[end - low[cue]] - off[start - low[cue]]) / max(1.0, expected)
                    cost = ((size - expected) / spread) ** 2 / 2 + _TIME * timing + closing + cut[start]
                    cost += _SENTENCES * abs(stops[end] - stops[start] - said)
                    cost += _PAIRED * (away[end - low[cue]] - away[start - low[cue]])
                    options.append((previous[start][0] + cost, start, 0))
            for others in range(1, chain + 1):
                # The line on this cue and the `others` before it as on one: a sentence at most, and two full rows.
                head = cue - others
                earlier = costs[head - 1] if head else nothing
                lowest, highest = min(low[head : cue + 1]), max(high[head : cue + 1])
                if not lowest < end <= highest:
                    continue
                wanted = ratio * sum(asked[head : cue + 1])
                wide = _SPREAD * max(sum(lengths[head : cue + 1]), 1)
                shown = Cue(refs[cues[head]].start, ref.end, "")
                late = 0.0  # as `off` and `away`, on the whole chain
                for start in range(end - 1, lowest - 1, -1):
                    size = before[end] - before[start] - 1
                    if size > 2 * tuning.longest_line or (start < end - 1 and _parted(plain, start + 1)):
                        break
                    late += _TIME * _apart(times[start], shown) * (len(plain[start]) + 1) / max(1.0, wanted)
                    if pairs:
                        late += _PAIRED * sum(b < cues[head] or a > cues[cue] for a, b in pairs[start])
                    if start not in earlier:
                        continue
                    cost = (size - wanted) ** 2 / wide / 2 + late + closing + cut[start] + _CHAINED_CUE * others
                    cost += _SENTENCES * abs(stops[end] - stops[start] - said)
                    options.append((earlier[start][0] + cost, start, others))
            if options:
                found[end] = min(options)
        costs.append(found)
        previous = found
    units, end, cue = [], count, len(cues) - 1
    while cue >= 0:
        _, start, others = costs[cue][end]
        units += [(at, end, 0, True) for at in range(cue, cue - others, -1)]
        cue -= others
        units.append((cue, start, end - start, False))
        end, cue = start, cue - 1
    lines = [said.line for said in run for _ in range(said.count)]
    found = []
    for cue, start, size, chained in reversed(units):
        ref = refs[cues[cue]]
        # A cue of no words lends no time either way: a line's end or start is its worded cues', not a mumble's.
        if chained:
            joined = True
        elif size:
            joined = (
                cue > 0
                and cues[cue - 1] not in quiet
                and _said_over(lines[start], refs[cues[cue - 1]], tuning.smallest_overlap)
            )
        else:
            joined = start > 0 and cues[cue] not in quiet and _said_over(lines[start - 1], ref, tuning.smallest_overlap)
        style = lines[min(start, count - 1)].style
        found.append(Unit(ref.start, ref.end, first + start, size, cues[cue], style, joined=joined, chained=chained))
    return found


def _chain(refs: Sequence[Cue], first: int, last: int, quiet: frozenset[int]) -> int:
    """How many cues before `last`, from `first` on, a line said over it may be said over too, as a whole: those of one
    sentence of one speaker, a short pause apart at most, none without words or sung."""
    if last in quiet or not _chainable(refs[last].text):
        return 0
    for at in range(last - 1, max(first, last - _CHAIN + 1) - 1, -1):
        before, after = refs[at], refs[at + 1]
        if (
            at in quiet
            or not _chainable(before.text)
            or _ends_sentence(before.text)
            or " ".join(plain_words(after.text)).startswith(_DASHES)
            or after.start - before.end > _CHAIN_PAUSE
            or refs[last].end - before.start > _CHAIN_LENGTH
        ):
            return last - 1 - at
    return last - max(first, last - _CHAIN + 1)


def _chainable(text: str) -> bool:
    return not wordless(text) and not any(note in text for note in _NOTES)


def _parted(plain: Sequence[str], at: int) -> bool:
    """Whether a sentence or a speaker ends before word `at`."""
    return _ended(plain[at - 1]) or plain[at].startswith(_DASHES)


def _cut_cost(plain: Sequence[str], at: int, opens: bool, breaks: bool, pull: float, shared: bool = False) -> float:
    """What a cut before word `at` costs: nothing between two lines, `_INSIDE` inside a sentence, less what the
    punctuation or a line break there saves, times the pull. At an ellipsis the sentence goes on, so a cut between two
    lines there is one inside a sentence at a line break, whatever the pull: a strong one would make it free. Where the
    reference trails off at the cut too (`shared`), an ellipsis ends a sentence as the other marks do, unless the word
    after opens with one: its translator marked it as taken up again."""
    previous = plain[at - 1].rstrip(_CLOSING)
    shared = shared and not plain[at].startswith(_ELLIPSIS)
    # A line break of the subtitle's own cue after a trailing ellipsis, before a capital: the translator put another
    # speaker's line there, not the rest of the sentence.
    spoken = breaks and previous.endswith(_ELLIPSIS) and _capital(plain[at])
    if (
        not shared
        and not spoken
        and not plain[at].startswith(_DASHES)
        and (plain[at].startswith(_ELLIPSIS) or previous.endswith(_ELLIPSIS))
    ):
        return _INSIDE * (1 - (_BREAK if breaks or opens else 0.0))
    if plain[at].startswith(_DASHES) or _ended(previous) or spoken or (shared and previous.endswith(_ELLIPSIS)):
        saved = _ENDED
    elif previous.endswith((",", ";", ":")):
        saved = _COMMA
    else:
        saved = _BREAK if breaks else 0.0
    cost = _INSIDE * (1 - pull * saved)
    return min(cost, 0.0) if opens else cost


def _apart(time: float, cue: Cue) -> float:
    return max(0.0, cue.start - time, time - cue.end)


def _ended(text: str) -> bool:
    """Whether the subtitle's text ends a sentence, which at an ellipsis it does not."""
    text = text.rstrip(_CLOSING)
    return text.endswith(_SENTENCE_ENDS) and not text.endswith(_ELLIPSIS)


def _capital(word: str) -> bool:
    """Whether the word's first letter is a capital: it starts a sentence rather than going on with one."""
    letter = _LETTERS.search(word)
    return letter is not None and letter.group()[0].isupper()


def _sentences(text: str) -> int:
    """The sentences a reference cue ends. An ellipsis counts here: read otherwise, a cue of trailing moans
    ("Oh... oh!") reads as one sentence and draws a line to it, shifting the lines before."""
    return sum(word.rstrip(_CLOSING).endswith(_SENTENCE_ENDS) for word in plain_words(text))


def _ends_sentence(text: str) -> bool:
    """Whether a reference cue ends a sentence, an ellipsis counting."""
    return " ".join(plain_words(text)).rstrip(_CLOSING).endswith(_SENTENCE_ENDS)


def _trails_off(text: str) -> bool:
    """Whether a reference cue ends on an ellipsis, its sentence going on in the next."""
    return " ".join(plain_words(text)).rstrip(_CLOSING).endswith(_ELLIPSIS)


def wordless(text: str) -> bool:
    """Whether the cue holds sounds but no words, beside its descriptions: every run of letters has no vowel, or is a
    short pattern repeated. False where nothing can be told: digits, capitals, other scripts, under three letters."""
    bare = unicodedata.normalize("NFC", beside_descriptions(text)).replace("'", "").replace("’", "")  # noqa: RUF001
    found = _LETTERS.findall(bare)
    if any(char.isdigit() for char in bare) or sum(map(len, found)) < 3:
        return False
    return all(_sound(token) for token in found)


def _sound(token: str) -> bool:
    if token.isupper() or not all(unicodedata.name(char, "").startswith(_JUDGED) for char in token):
        return False
    low = token.lower()
    if re.sub(r"(.)\1+", r"\1", low) in _VOWELLESS:
        return False
    if not any(unicodedata.normalize("NFD", char)[0] in _VOWELS for char in low):
        return True
    # One vowel held ("aaa") is a cry the translation may well write.
    return len(set(low)) > 1 and re.fullmatch(r"(.{1,3}?)\1{2,}", low) is not None


def _joined(words: Sequence[str]) -> list[str]:
    """The words with each pair of ellipses where a sentence was cut ("a part..." "...of it.") dropped, as both
    halves now lie on one cue. A word that would be left without letters, such as a lone "....", keeps its marks."""
    found = list(words)
    for at in range(1, len(found)):
        head, tail = _TRAILING.sub(r"\1", found[at - 1]), _LEADING.sub(r"\1", found[at])
        if head != found[at - 1] and tail != found[at] and _lettered(head) and _lettered(tail):
            found[at - 1], found[at] = head, tail
    return found


def _lettered(word: str) -> bool:
    return any(char.isalnum() for char in _OVERRIDE.sub("", word))


def unmarked(word: str) -> str:
    """A word without an ellipsis at its start or end: the same word before and after re-split joins a cut sentence."""
    return _EDGES.sub("", word)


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


def word_count(text: str) -> int:
    """How many words of the line `by_timing` lays, its markup going with them."""
    return len(_tokens(text))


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


def _lines(words: Sequence[str], wanted: int, tuning: Tuning, held: Sequence[float] = ()) -> str:
    """The words on the lines of a reference cue that has `wanted`: one line per speaker where the text starts with a
    speaker's dash, else two balanced lines for a long text on a cue of two, else one. With `held`, how tightly each
    word holds to the one before, the lines are cut between two phrases, as near the middle as those allow."""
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
    if not held:
        at = min(range(1, len(words)), key=lambda cut: abs(before[cut] - (length + 1 - before[cut])))
    else:
        tight = [*held[:-1], max(held[-1], _ALONE)]

        def cost(cut: int) -> float:
            top, bottom = before[cut] - 1, length - before[cut]
            over = _OVER * max(0, top - tuning.longest_line, bottom - tuning.longest_line)
            return over + tight[cut] + _UNEVEN * ((top - bottom) / length) ** 2 + (_TOP_HEAVY if top > bottom else 0.0)

        at = min(range(1, len(words)), key=cost)
        if length <= tuning.longest_line and tight[at] > _TORN:
            return " ".join(words)
    return " ".join(words[:at]) + "\n" + " ".join(words[at:])
