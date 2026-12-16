"""The reference's cues started at their first heard word, for re-split.

A disc's cue that follows another closely often comes up where the cue before it is cut, not where its own first word
is said; inside one speaker's speech the voice map hears no pause to tell. The heard words do: each reference word is
matched, in order, with a word the speech-to-text model heard, and a cue that follows the one before within
`CHAINED` (or follows a mumble, whose time a neighbour's words often fill) starts at its first word's heard start
where the two differ by more than `APART`. Measured against a hand-timed episode: a cue after a pause keeps the
starts step's move, which the hand starts agree with, and a later start that would leave the cue under `SHORTEST` is
not taken, as it makes lines too short to read.
"""

from __future__ import annotations

import difflib
import json
import re
from collections.abc import Sequence
from dataclasses import dataclass, replace
from pathlib import Path

from showrunner.core.cue import Cue
from showrunner.stages.subtitles.words import HeardWord

CHAINED = 0.25  # seconds between a cue and the one before it within which it is said on from it
APART = 0.2  # seconds a cue's start and its first heard word must differ by before it moves
_REACH = 1.5  # seconds at most between a cue's start and its first heard word
_MATCH_REACH = 8.0  # seconds at most between a reference word's cue and the heard word matched with it
SHORTEST = 1.0  # seconds a cue whose start moves later keeps at least
_ORDER = 0.1  # seconds a moved start keeps from the cue before's start and the next one's
_MARKUP = re.compile(r"\{[^}]*\}|<[^>]*>")
_NOT_WORD = re.compile(r"[^\w']")
_REPORT = ".heard.json"


@dataclass(frozen=True, slots=True)
class Started:
    """The reference with its cues started on the heard words, and the cues moved, by index."""

    cues: tuple[Cue, ...]
    moved: frozenset[int]


def first_words(reference: Sequence[Cue], words: Sequence[HeardWord]) -> dict[int, float]:
    """Each reference cue, by index, that opens on a word and whose first word was heard: where that word starts. A cue
    that opens with a speaker's dash or a note is left out, as measured. The words are matched in order, the same word
    heard more than `_MATCH_REACH` from its cue not counting."""
    said: list[tuple[str, int, bool]] = []  # each reference word, its cue, and whether the cue opens on it
    for index, cue in enumerate(reference):
        for at, token in enumerate(_MARKUP.sub("", cue.text).split()):
            if plain := _plain(token):
                said.append((plain, index, at == 0))
    heard = [(plain, word.start) for word in words if (plain := _plain(word.text))]
    matcher = difflib.SequenceMatcher(None, [w for w, _, _ in said], [w for w, _ in heard], autojunk=False)
    found: dict[int, float] = {}
    for a, b, size in matcher.get_matching_blocks():
        for k in range(size):
            _, index, first = said[a + k]
            start = heard[b + k][1]
            cue = reference[index]
            if first and cue.start - _MATCH_REACH <= start <= cue.end + _MATCH_REACH:
                found[index] = start
    return found


def started(reference: Sequence[Cue], words: Sequence[HeardWord], quiet: Sequence[bool]) -> Started:
    """`reference` (in its own order) with each chained cue started at its first heard word; `quiet` tells, per cue,
    one that says no words (a mumble). A cue that now starts before the one before it ends ends that one there."""
    heard = first_words(reference, words)
    cues: list[Cue] = []
    moved: set[int] = set()
    for index, cue in enumerate(reference):
        start = cue.start
        at = heard.get(index)
        before = reference[index - 1] if index else None
        after = reference[index + 1] if index + 1 < len(reference) else None
        chained = before is not None and (cue.start - before.end <= CHAINED or quiet[index - 1])
        low = cues[-1].start + _ORDER if cues else 0.0
        high = max(cue.start, cue.end - SHORTEST)
        if after is not None:
            high = min(high, after.start - _ORDER)
        if at is not None and chained and APART < abs(at - cue.start) <= _REACH and low <= at <= high:
            start = round(at, 3)
            moved.add(index)
            if cues and cues[-1].start < start < cues[-1].end:
                cues[-1] = replace(cues[-1], end=start)
        cues.append(replace(cue, start=start) if start != cue.start else cue)
    return Started(tuple(cues), frozenset(moved))


def _plain(word: str) -> str:
    return _NOT_WORD.sub("", word.lower()).strip("'")


def write_report(output: Path, moved: int = 0, failed: str = "") -> None:
    """What the heard words did for the re-split that writes `output`: the lines started on them, or why the words could
    not be heard."""
    report_path(output).write_text(json.dumps({"moved": moved, "failed": failed}), encoding="utf-8")


def read_report(output: Path) -> tuple[int, str] | None:
    """The lines the re-split that writes `output` started on the heard words and why none could be, if so; None where
    it read no words."""
    try:
        found = json.loads(report_path(output).read_text(encoding="utf-8"))
        return int(found.get("moved", 0)), str(found.get("failed", ""))
    except (OSError, ValueError, TypeError, AttributeError):
        return None


def report_path(output: Path) -> Path:
    return output.with_name(output.name + _REPORT)
