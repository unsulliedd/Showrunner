"""Timing fixes of a finished subtitle: the end of a line too short or too fast to read moves later, and the end of a
line that overlaps the next moves back, within the room before the next line less the gap kept. Starts never move, so
the sync and the starts at the speech stay; a line the quality checks do not flag keeps its end.

The logic follows Subtitle Edit's fixes of duration limits and of overlapping display times, with the room before the
next line as the only bound: a line is stretched toward the limit and no further, so the fix changes what the report
finds and nothing else.
"""

from __future__ import annotations

import json
import math
import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING

from showrunner.core.cue import Cue, read_cues, write_cues
from showrunner.stages.subtitles.quality import FASTEST, SHORTEST, characters
from showrunner.tools.sync import Setting, SettingKind

if TYPE_CHECKING:
    from showrunner.stages.subtitles.work import StepWork

# A changed fix gives another result for the same subtitle, so a kept result of an older revision is made again.
REVISION = 1
GAP = 0.08  # seconds kept before the next line: two frames, below which two lines read as one
# The keys of the place's timing values, as the row's fields keep them.
SHORTEST_KEY, FASTEST_KEY, GAP_KEY, OVERLAPS_KEY = "shortest", "fastest", "gap", "overlaps"
CUT_BACK = "cut"  # the Overlaps value that cuts an overlapping end back; empty leaves it
_FIXES = ".timing.json"


@dataclass(frozen=True, slots=True)
class Timing:
    """A place's timing values; None where its field is empty. The fixes leave an empty part as it is, and the
    quality report reads an empty limit as its default."""

    shortest: float | None = None  # seconds on screen at least
    fastest: float | None = None  # characters a second at most
    gap: float | None = None  # seconds kept before the next line; empty is `GAP`
    cut_back: bool = False  # overlapping ends move back to the next start less the gap

    @classmethod
    def of(cls, values: Mapping[str, str]) -> Timing:
        """The values as the row keeps them, as text; one that is no positive number counts as empty."""
        return cls(
            _number(values.get(SHORTEST_KEY)),
            _number(values.get(FASTEST_KEY)),
            _number(values.get(GAP_KEY), zero=True),
            values.get(OVERLAPS_KEY) == CUT_BACK,
        )

    @property
    def kept(self) -> float:
        return GAP if self.gap is None else self.gap

    @property
    def limits(self) -> tuple[float, float]:
        """The quality report's limits: shortest on screen and fastest reading speed, their defaults where empty."""
        return (self.shortest or SHORTEST, self.fastest or FASTEST)

    @property
    def fixes_something(self) -> bool:
        return self.shortest is not None or self.fastest is not None or self.cut_back

    def every(self) -> Timing:
        """Every part, with the place's value or its default: what an explicit Fix timing asks for."""
        shortest, fastest = self.limits
        return Timing(shortest, fastest, self.kept, True)

    def settings(self) -> tuple[tuple[str, str], ...]:
        """The parts that are set, as a step's settings, sorted so the same values plan the same work."""
        found = {SHORTEST_KEY: self.shortest, FASTEST_KEY: self.fastest, GAP_KEY: self.gap}
        values = [(key, repr(value)) for key, value in found.items() if value is not None]
        return tuple(sorted([*values, *([(OVERLAPS_KEY, CUT_BACK)] if self.cut_back else [])]))


@dataclass(frozen=True, slots=True)
class Fix:
    """One line's end moved: the line by its index, start and text, and its end before and after."""

    index: int
    start: float
    text: str
    before: float
    after: float


def fix(cues: Sequence[Cue], timing: Timing, only: int | None = None) -> list[Fix]:
    """The ends the timing fixes move, in order; `only` limits them to one line. An overlap is cut back first, unless
    that would leave the line shorter than the shortest on screen; then a line too short or too fast is stretched
    toward its limit, up to the next start less the gap. New ends are rounded up to the whole millisecond, so a line
    stretched to exactly the limit is not flagged by the rounding, and never past the room."""
    shortest, _fastest = timing.limits
    found = []
    for index, cue in enumerate(cues):
        if only is not None and index != only:
            continue
        following = cues[index + 1] if index + 1 < len(cues) else None
        start, end = _ms(cue.start), _ms(cue.end)
        room = _ms(following.start - timing.kept) if following is not None else None
        overlapping = following is not None and room is not None and _ms(following.start) < end
        if timing.cut_back and overlapping and room is not None and room - start >= _ms(shortest):
            end = room
        wanted = end
        if timing.shortest is not None and end - start < _ms(timing.shortest):
            wanted = max(wanted, start + _ms(timing.shortest))
        count = characters(cue.text)
        if timing.fastest is not None and count and (end <= start or count / (end - start) * 1000 > timing.fastest):
            wanted = max(wanted, start + math.ceil(count * 1000 / timing.fastest - 1e-6))
        if wanted > end:
            end = wanted if room is None else max(end, min(wanted, room))
        if end != _ms(cue.end):
            found.append(Fix(index, cue.start, cue.text, cue.end, end / 1000))
    return found


def fixed(cues: Sequence[Cue], fixes: Sequence[Fix]) -> list[Cue]:
    """The cues with the fixes' ends."""
    ends = {f.index: f.after for f in fixes}
    return [replace(cue, end=ends[n]) if n in ends else cue for n, cue in enumerate(cues)]


def timing_runner(work: StepWork, cancel: threading.Event | None) -> None:
    """The timing step: the previous result with the fixes its settings ask for, and the fixes kept beside it, written
    first so a result is never kept without them."""
    if work.source is None:
        raise ValueError("the timing step needs the subtitle it fixes")
    cues = read_cues(work.source, work.language)
    found = fix(cues, Timing.of(dict(work.step.settings)))
    write_fixes(work.output, found)
    write_cues(work.output, fixed(cues, found), like=work.source, language=work.language)


def timing_settings() -> list[tuple[str, Setting]]:
    """The Timing row's fields under their keys, each with the default choosing Fix where there is room fills in."""
    return [
        (SHORTEST_KEY, Setting(SHORTEST_KEY, SettingKind.NUMBER, _text(SHORTEST))),
        (FASTEST_KEY, Setting(FASTEST_KEY, SettingKind.NUMBER, _text(FASTEST))),
        (GAP_KEY, Setting(GAP_KEY, SettingKind.NUMBER, _text(GAP))),
        (OVERLAPS_KEY, Setting(OVERLAPS_KEY, SettingKind.CHOICE, CUT_BACK, (CUT_BACK,))),
    ]


def read_fixes(result: Path) -> list[Fix]:
    """The fixes kept beside a timing step's result; none before it ran or when lost."""
    try:
        found = json.loads(fixes_path(result).read_text(encoding="utf-8"))
        return [Fix(int(i), float(s), str(t), float(b), float(a)) for i, s, t, b, a in found]
    except (OSError, ValueError, TypeError):
        return []


def write_fixes(result: Path, fixes: Sequence[Fix]) -> None:
    rows = [[f.index, f.start, f.text, f.before, f.after] for f in fixes]
    fixes_path(result).write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")


def fixes_path(result: Path) -> Path:
    return result.with_name(result.name + _FIXES)


def _ms(seconds: float) -> int:
    return round(seconds * 1000)


def _number(text: str | None, zero: bool = False) -> float | None:
    try:
        value = float(text) if text else None
    except ValueError:
        return None
    return value if value is not None and math.isfinite(value) and (value > 0 or (zero and value == 0)) else None


def _text(value: float) -> str:
    return f"{value:g}"
