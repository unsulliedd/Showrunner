"""The quality report of a finished subtitle: the cues too fast to read, those on screen too short a time, and those
that overlap the next. The checks only report; they never change the file. The AI windows that fell back are kept by
the translate and re-split steps' own reports."""

from __future__ import annotations

import itertools
import json
import re
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from pathlib import Path

from showrunner.core.cue import Cue

# A changed check gives another report for the same subtitle, so a kept report of an older revision is made again.
REVISION = 2
# Subtitle Edit's defaults (`GeneralSettings`: SubtitleMaximumCharactersPerSeconds, SubtitleMinimumDisplayMilliseconds).
FASTEST = 25.0  # characters per second
SHORTEST = 1.0  # seconds
_REPORT = ".quality.json"
_OVERRIDE = re.compile(r"\{[^}]*\}")
_SPACE = re.compile(r"\s")


@dataclass(frozen=True, slots=True)
class QualityReport:
    """The cues of a finished subtitle that need a look, each by its index in the subtitle, counted from 0."""

    too_fast: tuple[int, ...] = ()
    too_short: tuple[int, ...] = ()
    overlaps: tuple[int, ...] = ()  # the earlier cue of each pair
    revision: int = REVISION
    # The limits it was made with: a place whose limits are now others makes it again.
    shortest: float = SHORTEST
    fastest: float = FASTEST

    @property
    def problems(self) -> int:
        return len(self.too_fast) + len(self.too_short) + len(self.overlaps)


def characters(text: str) -> int:
    """The characters a reader reads in a cue, counted as Subtitle Edit's "no spaces" way does: styling tags, spaces
    and line breaks left out."""
    return len(_SPACE.sub("", _OVERRIDE.sub("", text)))


def speed(cue: Cue) -> float:
    """Characters per second; a cue with no time on screen is as fast as can be."""
    duration = cue.end - cue.start
    return characters(cue.text) / duration if duration > 0 else float("inf")


def check(cues: Sequence[Cue], limits: tuple[float, float] = (SHORTEST, FASTEST)) -> QualityReport:
    """The checks over the cues of a finished subtitle, in the order the file holds them, by the place's limits:
    shortest on screen and fastest reading speed. Times are compared in whole milliseconds, as a subtitle file holds
    them."""
    shortest, fastest = limits
    too_fast = tuple(n for n, cue in enumerate(cues) if characters(cue.text) and _speed(cue) > fastest)
    too_short = tuple(n for n, cue in enumerate(cues) if _ms(cue.end) - _ms(cue.start) < _ms(shortest))
    overlaps = tuple(n for n, (cue, after) in enumerate(itertools.pairwise(cues)) if after.start < cue.end)
    return QualityReport(too_fast, too_short, overlaps, shortest=shortest, fastest=fastest)


def read_report(result: Path, limits: tuple[float, float] = (SHORTEST, FASTEST)) -> QualityReport | None:
    """The report kept beside a finished subtitle's result; None before it was made, when lost, of an older revision,
    or made with other limits."""
    try:
        found = json.loads(report_path(result).read_text(encoding="utf-8"))
        report = QualityReport(**{key: tuple(v) if isinstance(v, list) else v for key, v in found.items()})
    except (OSError, ValueError, TypeError):
        return None
    return report if report.revision == REVISION and (report.shortest, report.fastest) == limits else None


def _speed(cue: Cue) -> float:
    duration = _ms(cue.end) - _ms(cue.start)
    return characters(cue.text) * 1000 / duration if duration > 0 else float("inf")


def _ms(seconds: float) -> int:
    return round(seconds * 1000)


def write_report(result: Path, report: QualityReport) -> None:
    report_path(result).write_text(json.dumps(asdict(report)), encoding="utf-8")


def report_path(result: Path) -> Path:
    return result.with_name(result.name + _REPORT)
