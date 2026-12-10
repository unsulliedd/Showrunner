"""Meaning anchors: each line of a subtitle paired with the reference cue that says the same thing, by a multilingual
sentence model and with no timing at all. The pairs tell the sync the frame-rate stretch the subtitle needs, the level
(the shift) of each part of it and where the parts are cut, and which lines have no partner.

One line alone is too short to pair by meaning (a right cue and the best wrong one score alike); the order of both
files is what decides: the pairs are the order-keeping set that scores best as a whole, either side free to leave a
line or a cue out.
"""

from __future__ import annotations

import itertools
import json
import re
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from showrunner.core.cue import Cue
from showrunner.core.language import Language
from showrunner.stages.subtitles.sounds import beside_descriptions
from showrunner.tools.meaning import LANGUAGES

if TYPE_CHECKING:
    import numpy as np

# A pair counts for what its score has over this; set on a file whose truth is known.
PAIRED_ABOVE = 0.82
# An anchor this far, in seconds, from the median of its neighbours is a wrong pair.
_STRAY, _NEIGHBOURS = 1.0, 15
# The price of a cut, in squared seconds of anchors off their level: a cut must explain more than this to be made.
_CUT_COST = 4.0
_SHORTEST_PIECE = 5  # anchors
# The anchors act only where at least this share of the lines, and this many, found a partner at the level of their
# neighbours: 58-88 % on right files measured, 12-16 % on a subtitle against another episode.
_TRUSTED_SHARE, _TRUSTED_FEWEST = 0.35, 20
# The usual frame-rate changes, as the rates the subtitle was timed for and the video's: its times are multiplied by
# the first over the second.
RATES = ((24.0, 23.976), (25.0, 24.0), (25.0, 23.976))
# The cheapest stretch must cost this much less, as a share, than the next to be taken, unless the video's own frame
# rate says which change to 25 frames it is: inside the pieces both fit, each with its own cuts.
_STRETCH_MARGIN = 0.1
_SAME_RATE = 0.01  # frames a second apart that are one rate
_TAGS = re.compile(r"<[^>]*>|\{[^}]*\}")
_DASH = re.compile(r"^\s*[-–—]\s*", re.MULTILINE)  # noqa: RUF001

type Embed = Callable[[Sequence[str]], np.ndarray]


@dataclass(frozen=True, slots=True)
class Piece:
    first: int  # the first line of the piece
    last: int
    level: float  # seconds from the stretched line to its cue: what the piece is off by


@dataclass(frozen=True, slots=True)
class Anchors:
    """What the meaning model found between a subtitle and its reference."""

    lines: int
    matched: int  # the lines with a partner, a line joined with the next in one pair included
    steady: int  # the pairs at the level of their neighbours: a wrong pair, or one of another file, lies apart
    pairs: tuple[tuple[int, int, float], ...]  # line, cue (of the spoken cues), score; in order
    alone: tuple[int, ...]  # the lines with no partner
    # The rates (timed for, video) of the change to or from 25 frames a second the pieces fit clearly best; None where
    # none does, which leaves the stretch to the engine.
    rates: tuple[float, float] | None
    pieces: tuple[Piece, ...]  # under the stretch the pairs fit best, taken or not
    cuts: tuple[float, ...]  # where each piece after the first starts in the video, in seconds
    trusted: bool  # enough lines found a partner for the sync to act on
    model: str  # the model's digest
    scale: float = 1.0  # the stretch the pieces were cut under: `stretch` where there is one, else the best fit

    @property
    def stretch(self) -> float | None:
        return None if self.rates is None else self.rates[0] / self.rates[1]


# Codes the app gives a language that the model's list writes another way.
_SAME = {"nb": "no", "nn": "no", "fil": "tl"}


def covers(language: Language) -> bool:
    """Whether the meaning model was trained on `language`."""
    return any(_SAME.get(code, code) in LANGUAGES for code in language.codes)


def text_of(cue: Cue) -> str:
    """A cue's words as one line: no markup, no sound descriptions, no speaker dashes."""
    return " ".join(_DASH.sub("", beside_descriptions(_TAGS.sub("", cue.text))).split())


def scores(lines: Sequence[str], cues: Sequence[str], embed: Embed) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """How well each line says what each cue says, from 0 to 1: the best of the line against the cue, against the cue
    and the next together, and the line and the next together against the cue (a translation joins and splits lines).
    Also which of the three won: 0, 1 or 2, so a second line or cue it took in is not left alone."""
    import numpy as np

    joined_cues = [f"{a} {b}" for a, b in itertools.pairwise(cues)]
    joined_lines = [f"{a} {b}" for a, b in itertools.pairwise(lines)]
    texts = [*lines, *cues, *joined_cues, *joined_lines]
    vectors = embed(texts)
    n, m = len(lines), len(cues)
    line, cue = vectors[:n], vectors[n : n + m]
    cue_pair, line_pair = vectors[n + m : n + 2 * m - 1], vectors[n + 2 * m - 1 :]
    single = line @ cue.T
    by_cues = np.full((n, m), -1.0, np.float32)
    by_lines = np.full((n, m), -1.0, np.float32)
    if m > 1:
        by_cues[:, : m - 1] = line @ cue_pair.T
    if n > 1:
        by_lines[: n - 1, :] = line_pair @ cue.T
    stacked = np.stack([single, by_cues, by_lines])
    best = stacked.max(0)
    # A line or cue with no words pairs with nothing.
    best[[i for i, text in enumerate(lines) if not text], :] = -1.0
    best[:, [j for j, text in enumerate(cues) if not text]] = -1.0
    return best, stacked.argmax(0), vectors


def align(
    score: np.ndarray, above: float = PAIRED_ABOVE, cancel: Callable[[], None] | None = None
) -> list[tuple[int, int]]:
    """The pairs (line, cue), both increasing, whose scores over `above` add up to the most; a line or a cue left out
    costs nothing."""
    import numpy as np

    n, m = score.shape
    gain = score - above
    best = np.zeros((n + 1, m + 1), np.float64)
    for i in range(1, n + 1):
        if cancel is not None:
            cancel()
        row = best[i - 1].copy()
        np.maximum(row[1:], best[i - 1, :-1] + gain[i - 1], out=row[1:])
        best[i] = np.maximum.accumulate(row)
    pairs: list[tuple[int, int]] = []
    i, j = n, m
    while i > 0 and j > 0:
        if best[i, j] == best[i - 1, j]:
            i -= 1
        elif best[i, j] == best[i, j - 1]:
            j -= 1
        else:
            pairs.append((i - 1, j - 1))
            i, j = i - 1, j - 1
    return pairs[::-1]


def _pieces(offsets: np.ndarray) -> tuple[list[tuple[int, int]], float]:
    """The anchors cut into runs of one level each (by index, the last excluded) at the least cost: the squared
    distance of each anchor from its run's mean, and `_CUT_COST` a cut."""
    import numpy as np

    count = len(offsets)
    total = np.concatenate([[0.0], np.cumsum(offsets)])
    squares = np.concatenate([[0.0], np.cumsum(offsets**2)])
    cost = np.full(count + 1, np.inf)
    cost[0] = -_CUT_COST
    start = np.zeros(count + 1, np.int64)
    for end in range(_SHORTEST_PIECE, count + 1):
        begins = np.arange(0, end - _SHORTEST_PIECE + 1)
        sizes = end - begins
        spread = squares[end] - squares[begins] - (total[end] - total[begins]) ** 2 / sizes
        tried = cost[begins] + spread + _CUT_COST
        at = int(np.argmin(tried))
        cost[end], start[end] = tried[at], begins[at]
    if count < _SHORTEST_PIECE:
        return ([(0, count)] if count else []), float(np.sum((offsets - offsets.mean()) ** 2)) if count else 0.0
    runs: list[tuple[int, int]] = []
    end = count
    while end > 0:
        runs.append((int(start[end]), end))
        end = int(start[end])
    return runs[::-1], float(cost[count])


def _kept(offsets: np.ndarray) -> np.ndarray:
    """Which anchors lie near the median of their neighbours: the others are wrong pairs."""
    import numpy as np

    half = _NEIGHBOURS // 2
    medians = np.array([np.median(offsets[max(0, k - half) : k + half + 1]) for k in range(len(offsets))], np.float64)
    return np.abs(offsets - medians) <= _STRAY


def steady_runs(
    pairs: Sequence[tuple[int, int]], line_starts: Sequence[float], cue_starts: Sequence[float], scale: float
) -> tuple[list[list[tuple[int, float]]], float]:
    """The pairs at the level of their neighbours, as (line, offset), cut into runs of one level each, the offset being
    the cue's start less the line's stretched by `scale`; with the cost of that cut."""
    import numpy as np

    if not pairs:
        return [], 0.0
    offsets = np.array([cue_starts[j] for _, j in pairs]) - np.array([line_starts[i] for i, _ in pairs]) * scale
    kept = _kept(offsets)
    used = [(pair[0], float(offset)) for pair, offset, keep in zip(pairs, offsets, kept, strict=True) if keep]
    runs, cost = _pieces(offsets[kept])
    return [used[first:end] for first, end in runs], cost


def _rates_tried(
    pairs: Sequence[tuple[int, int]], line_starts: Sequence[float], cue_starts: Sequence[float]
) -> list[tuple[float, tuple[float, float]]]:
    tried = [
        (steady_runs(pairs, line_starts, cue_starts, rates[0] / rates[1])[1], rates)
        for rates in ((1.0, 1.0), *RATES, *((b, a) for a, b in RATES))
    ]
    return sorted(tried)


def fit(
    pairs: Sequence[tuple[int, int]],
    line_starts: Sequence[float],
    cue_starts: Sequence[float],
    lines: int,
    frame_rate: float | None = None,
) -> tuple[tuple[float, float] | None, float, tuple[Piece, ...], int]:
    """The change to or from 25 frames a second the pairs fit clearly best, if one does; the stretch they fit best,
    clearly or not, the pieces under it (a drift left in would read as cuts) and how many pairs lie at their level.
    Where the cheapest is a change to or from 25 frames and the video's `frame_rate` matches the video side of one such
    change in its direction, that one is taken."""
    if not pairs:
        return None, 1.0, (), 0
    tried = _rates_tried(pairs, line_starts, cue_starts)
    best_cost, best = tried[0]
    rates: tuple[float, float] | None = best
    by_video = [
        candidate
        for candidate in (*RATES, *((b, a) for a, b in RATES))
        if 25.0 in candidate
        and (candidate[0] == 25.0) == (best[0] == 25.0)
        and frame_rate is not None
        and abs(candidate[1] - frame_rate) < _SAME_RATE
    ]
    if 25.0 in best and len(by_video) == 1:
        rates = by_video[0]
    # Between no change and 24 to 23.976 (0.1 %) the anchors cannot choose (measured); the engines can.
    elif 25.0 not in best or tried[1][0] - best_cost < _STRETCH_MARGIN * max(abs(tried[1][0]), 1e-9):
        rates = None
    scale = (rates or best)[0] / (rates or best)[1]
    return (
        rates,
        scale,
        pieces(pairs, line_starts, cue_starts, lines, scale),
        steady_count(pairs, line_starts, cue_starts, scale),
    )


def steady_count(
    pairs: Sequence[tuple[int, int]], line_starts: Sequence[float], cue_starts: Sequence[float], scale: float
) -> int:
    return sum(len(run) for run in steady_runs(pairs, line_starts, cue_starts, scale)[0])


def pieces(
    pairs: Sequence[tuple[int, int]],
    line_starts: Sequence[float],
    cue_starts: Sequence[float],
    lines: int,
    scale: float,
) -> tuple[Piece, ...]:
    """The pieces of the subtitle under `scale`, each with the median level of its pairs; a line between two pieces
    goes with the nearer paired line."""
    import numpy as np

    runs, _ = steady_runs(pairs, line_starts, cue_starts, scale)
    found: list[Piece] = []
    for number, run in enumerate(runs):
        begin = 0 if number == 0 else (runs[number - 1][-1][0] + run[0][0]) // 2 + 1
        last = lines - 1 if number == len(runs) - 1 else (run[-1][0] + runs[number + 1][0][0]) // 2
        found.append(Piece(begin, last, round(float(np.median([offset for _, offset in run])), 3)))
    return tuple(found)


def anchors(
    lines: Sequence[Cue],
    cues: Sequence[Cue],
    embed: Embed,
    model: str,
    cancel: Callable[[], None] | None = None,
    frame_rate: float | None = None,
) -> Anchors:
    """The meaning anchors of `lines` (the subtitle) against `cues` (the reference's spoken cues), for a video of
    `frame_rate` frames a second where it is known."""
    line_texts, cue_texts = [text_of(cue) for cue in lines], [text_of(cue) for cue in cues]
    score, kind, _ = scores(line_texts, cue_texts, embed)
    found = align(score, cancel=cancel)
    covered = {i for i, _ in found} | {i + 1 for i, j in found if kind[i, j] == 2}
    alone = tuple(i for i in range(len(lines)) if i not in covered and line_texts[i])
    rates, scale, cut, steady = fit(
        found, [cue.start for cue in lines], [cue.start for cue in cues], len(lines), frame_rate
    )
    worded = sum(1 for text in line_texts if text)
    trusted = steady >= max(_TRUSTED_FEWEST, _TRUSTED_SHARE * worded)
    cuts = tuple(round(lines[piece.first].start * scale + piece.level, 3) for piece in cut[1:])
    return Anchors(
        len(lines),
        len(covered),
        steady,
        tuple((i, j, round(float(score[i, j]), 4)) for i, j in found),
        alone,
        rates,
        cut,
        cuts,
        trusted,
        model,
        scale,
    )


def write_anchors(path: Path, found: Anchors) -> None:
    path.write_text(json.dumps(asdict(found)), encoding="utf-8")


def read_anchors(path: Path) -> Anchors | None:
    """The anchors kept at `path`; None where there are none or they cannot be read."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return Anchors(
            int(raw["lines"]),
            int(raw["matched"]),
            int(raw["steady"]),
            tuple((int(i), int(j), float(s)) for i, j, s in raw["pairs"]),
            tuple(int(i) for i in raw["alone"]),
            None if raw["rates"] is None else (float(raw["rates"][0]), float(raw["rates"][1])),
            tuple(Piece(int(p["first"]), int(p["last"]), float(p["level"])) for p in raw["pieces"]),
            tuple(float(at) for at in raw["cuts"]),
            bool(raw["trusted"]),
            str(raw["model"]),
            float(raw["scale"]),
        )
    except (OSError, ValueError, KeyError, TypeError, IndexError):
        return None
