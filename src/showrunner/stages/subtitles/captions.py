"""Burned-in captions: text drawn into the picture where the reference has no cue, such as the translation of foreign
speech a disc does not subtitle. Only the holes of a reference (speech it says nothing over) are read, so a file with
none reads no frame. The lines said in a hole are then laid on the captions read there.

Reading: a few frames a second of the bottom of the picture; a cheap check for outlined white text on a smaller copy of
each; a caption is text that holds still over two frames or more, read once by Tesseract from the pixels that are text
in every one of its frames, so the moving picture falls away. A caption needs a few letters read with high confidence:
picture noise read as text has none.

Placing: the hole's lines are laid on its captions by re-split's ordered pass (time, length, sentence ends), their words
only read, never moved: a line starts where its first word lands and ends where its last does, its start taken back to
where the voice starts just before, as a caption is shown a moment after the voice. A line placed so is shown at the
top, over the caption it would cover. A hole with a single caption is left as it is: a lone text there is more likely
a sign than a caption.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Collection, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from itertools import pairwise
from pathlib import Path
from typing import TYPE_CHECKING

from showrunner.core.cue import Cue, write_cues
from showrunner.core.language import Language
from showrunner.stages.subtitles.resplit import Layout, Unit, by_timing, word_count
from showrunner.stages.subtitles.starts import FRAME
from showrunner.tools.ffmpeg.frames import FramesError, read_frames
from showrunner.tools.ocr.tesseract import ReadError, read_words, tesseract_code

if TYPE_CHECKING:
    import numpy as np

# Raised when the same video and reference give other captions, so captions kept from before are read again.
REVISION = 1
# Measured on two episodes of an animated show (1080p): 4 frames a second put a caption's start within 0.14 s of its
# first frame, either way, with no bias; the captions lie in the bottom 35 % of the picture, read at this size.
RATE = 4.0
BOTTOM = 0.35
WIDTH, HEIGHT = 1920, 378
WIDEN = 2.0  # seconds a hole is read beyond its first and last speech: the first caption can come before
# Outlined white text: a bright pixel with a dark one within `_REACH` pixels at full size (half that on the half-size
# copy the check reads), enough of them to be a word or more.
_BRIGHT, _DARK, _REACH = 200, 70, 4
_FEWEST_PIXELS = 1500
_HELD = 2  # frames a caption holds still for, at least: noise and animation change every frame
_SAME = 0.5  # the share of text pixels two frames of one caption have in common, at least
_ROWS_AROUND = 10
# A word is kept where read with this confidence and holding a letter; a caption needs `_SURE_LETTERS` letters in words
# read with `_SURE` or more. Captions read at 90-97 a word, noise below 60 but for marks with no letter.
_KEPT, _SURE, _SURE_LETTERS = 30.0, 85.0, 3
_REPEAT = 0.3  # seconds between two reads of one text that are one caption
_AT_ONCE = 4  # programs run at once
FEWEST = 2  # different captions a hole needs before its lines are laid on them
# How far before its caption a line's start may go back to where the voice starts. Measured on hand-synced lines: a
# caption shows up to 0.3 s after the voice starts; 0.5 s finds no wrong start on the files measured.
VOICE_BEFORE = 0.5
_APART = 0.1  # seconds a line starts after the line before it, at least, where its start goes back
_TOP = "{\\an8}"

# The grey frames of a stretch, as `read_frames` gives them, `WIDTH` by `HEIGHT` each.
type Frames = Callable[[float, float], bytes]
# The words of a picture (PGM bytes) with their confidence, as `read_words` gives them.
type Read = Callable[[bytes], list[tuple[str, float]]]


def widened(holes: Sequence[tuple[float, float]]) -> list[tuple[float, float]]:
    """The stretches to read: each hole `WIDEN` seconds wider at both ends, overlapping ones joined."""
    spans: list[tuple[float, float]] = []
    for start, end in sorted(holes):
        start, end = max(0.0, start - WIDEN), end + WIDEN
        if spans and start <= spans[-1][1]:
            spans[-1] = (spans[-1][0], max(spans[-1][1], end))
        else:
            spans.append((start, end))
    return spans


def text_mask(image: np.ndarray, reach: int = _REACH) -> np.ndarray:
    """The pixels of outlined white text: bright, with a dark pixel within twice `reach` pixels."""
    import numpy as np

    dark = image <= _DARK
    near = np.zeros_like(dark)
    for dy in (-2 * reach, -reach, 0, reach, 2 * reach):
        for dx in (-2 * reach, -reach, 0, reach, 2 * reach):
            near |= np.roll(np.roll(dark, dy, 0), dx, 1)
    return (image >= _BRIGHT) & near


def held(masks: Sequence[np.ndarray], fewest: float) -> list[tuple[int, int]]:
    """The runs of frames, first and last, whose text holds still: each with `fewest` text pixels or more, sharing more
    than `_SAME` of them with the frame before; runs shorter than `_HELD` frames are left out."""
    runs: list[tuple[int, int]] = []
    current: tuple[int, int] | None = None
    for index, mask in enumerate(masks):
        if mask.sum() < fewest:
            if current is not None:
                runs.append(current)
            current = None
            continue
        if current is not None:
            before = masks[current[1]]
            if (mask & before).sum() / (mask | before).sum() > _SAME:
                current = (current[0], index)
                continue
            runs.append(current)
        current = (index, index)
    if current is not None:
        runs.append(current)
    return [(first, last) for first, last in runs if last - first + 1 >= _HELD]


def caption_text(words: Sequence[tuple[str, float]]) -> str:
    """The caption the words read make: those read clearly enough that hold a letter, or none where too few letters
    were read with high confidence."""
    kept = [(word, confidence) for word, confidence in words if confidence >= _KEPT and _letters(word)]
    sure = sum(_letters(word) for word, confidence in kept if confidence >= _SURE)
    return " ".join(word for word, _ in kept) if sure >= _SURE_LETTERS else ""


def picture(mask: np.ndarray) -> bytes | None:
    """The text of `mask` as dark on light, cut to its rows, as a PGM picture; None where it holds no text."""
    import numpy as np

    rows = np.flatnonzero(mask.any(axis=1))
    if not rows.size:
        return None
    cut = mask[max(int(rows[0]) - _ROWS_AROUND, 0) : int(rows[-1]) + _ROWS_AROUND]
    grey = np.where(cut, 0, 255).astype(np.uint8)
    return f"P5 {grey.shape[1]} {grey.shape[0]} 255\n".encode("ascii") + grey.tobytes()


def read_captions(spans: Sequence[tuple[float, float]], frames: Frames, read: Read) -> list[Cue]:
    """The captions shown in `spans`, each with its start and end, in order."""
    import numpy as np

    with ThreadPoolExecutor(_AT_ONCE) as pool:
        grabbed = list(pool.map(lambda span: frames(*span), spans))
    found: list[tuple[float, float, np.ndarray]] = []
    for (start, _), raw in zip(spans, grabbed, strict=True):
        count = len(raw) // (WIDTH * HEIGHT)
        shots = np.frombuffer(raw[: count * WIDTH * HEIGHT], np.uint8).reshape(count, HEIGHT, WIDTH)
        small = [text_mask(shot[::2, ::2], _REACH // 2) for shot in shots]
        for first, last in held(small, _FEWEST_PIXELS / 4):
            both = np.logical_and.reduce([text_mask(shot) for shot in shots[first : last + 1]])
            found.append((start + first / RATE, start + (last + 1) / RATE, both))
    pictures = [picture(mask) for *_, mask in found]
    with ThreadPoolExecutor(_AT_ONCE) as pool:
        texts = list(pool.map(lambda image: caption_text(read(image)) if image is not None else "", pictures))
    captions: list[Cue] = []
    for (start, end, _), text in zip(found, texts, strict=True):
        if not text:
            continue
        if captions and captions[-1].text == text and start - captions[-1].end < _REPEAT:
            captions[-1] = replace(captions[-1], end=round(end, 3))
        else:
            captions.append(Cue(round(start, 3), round(end, 3), text))
    return captions


def onto_captions(
    cues: Sequence[Cue],
    lines: Collection[int],
    captions: Sequence[Cue],
    holes: Sequence[tuple[float, float]],
    speech: bytes | None,
    margin: float,
    heard: Sequence[Cue] = (),
) -> tuple[list[Cue], int, int]:
    """The subtitle `cues` with the lines said in a hole (`lines`, by number, each lying in its hole give or take
    `margin`) laid on the captions read there, and how many were; and where a hole has fewer than `FEWEST` different
    captions, laid on the sentences `heard` there instead, and how many were. A line whose first word lands on no
    caption, and every line of a hole with fewer than `FEWEST` different captions or sentences, stays as it is. Each
    line placed starts where its first word lands, or where the voice starts up to `VOICE_BEFORE` before (on the
    `speech` map, where there is one), and ends where its last word lands; one laid on a caption is shown at the top,
    one laid on what is heard where it is, as nothing is written in the picture there. A hole whose lines would then
    fall out of order with each other or the lines either side stays as it was; no line outside the hole moves, and the
    last ends by the next."""
    placed = list(cues)
    count = said = 0
    for first, last in holes:
        inside = [number for number in sorted(lines) if first - margin <= cues[number].start <= last + margin]
        if not inside:
            continue
        shown = [caption for caption in captions if caption.end > first - WIDEN and caption.start < last + WIDEN]
        on_captions = len({caption.text for caption in shown}) >= FEWEST
        if not on_captions:
            shown = [sentence for sentence in heard if sentence.end > first - WIDEN and sentence.start < last + WIDEN]
            if len({sentence.text for sentence in shown}) < FEWEST:
                continue
        laid, moved = _laid(placed, inside, shown, speech, at_top=on_captions)
        if moved and _in_order(laid, inside):
            placed = laid
            if on_captions:
                count += moved
            else:
                said += moved
    return placed, count, said


def _laid(
    cues: Sequence[Cue], inside: Sequence[int], shown: Sequence[Cue], speech: bytes | None, at_top: bool = True
) -> tuple[list[Cue], int]:
    """`cues` with the hole's lines `inside` laid on its captions or heard sentences `shown`, and how many were; shown
    at the top where `at_top`."""
    placed = list(cues)
    count = 0
    layout = by_timing([cues[number] for number in inside], shown, keep_sounds=False)
    units = [unit for unit in layout.units if unit.count]
    word = 0
    for number in inside:
        words = word_count(cues[number].text)
        if not words:
            continue
        start, end = _at(layout, units, word), _at(layout, units, word + words - 1, through=True)
        word += words
        if start is None:
            continue
        if speech is not None:
            # A line of the hole before it gives way, to its start; one outside the hole does not move.
            before = placed[number - 1] if number else None
            floor = None if before is None else before.start + _APART if number - 1 in inside else before.end
            start = _voice_start(speech, start, floor)
        if end is None or end <= start:
            end = start + cues[number].end - cues[number].start
        if number - 1 in inside and placed[number - 1].end > start:
            placed[number - 1] = replace(placed[number - 1], end=start)
        if number + 1 < len(cues) and number + 1 not in inside:
            end = min(end, cues[number + 1].start)
        text = top(cues[number].text) if at_top else cues[number].text
        placed[number] = replace(cues[number], start=start, end=end, text=text)
        count += 1
    return placed, count


def _in_order(cues: Sequence[Cue], inside: Sequence[int]) -> bool:
    """Whether the hole's lines start in order, with the lines either side, and each ends after it starts."""
    numbers = range(max(inside[0] - 1, 0), min(inside[-1] + 2, len(cues)))
    starts = [cues[number].start for number in numbers]
    return all(a <= b for a, b in pairwise(starts)) and all(cues[number].end > cues[number].start for number in inside)


def top(text: str) -> str:
    """The line shown at the top of the picture, unless it gives its own place."""
    return text if text.startswith("{\\an") else _TOP + text


def _at(layout: Layout, units: Sequence[Unit], word: int, through: bool = False) -> float | None:
    """Where the `word`-th word lies on the caption it was laid on, by the share of the caption's letters before it (or
    up to its end, `through`); None where it was laid on none."""
    unit = next(unit for unit in units if unit.first <= word < unit.first + unit.count)
    if unit.slot is None:
        return None
    before = sum(len(text) for text in layout.words[unit.first : word + 1 if through else word])
    total = sum(len(text) for text in layout.words[unit.first : unit.first + unit.count])
    return unit.start + (unit.end - unit.start) * before / max(total, 1)


def _voice_start(speech: bytes, start: float, floor: float | None) -> float:
    """`start`, or where the voice starts last within `VOICE_BEFORE` before it, unless that is before `floor`."""
    low, high = max(1, round((start - VOICE_BEFORE) / FRAME)), min(round(start / FRAME), len(speech) - 1)
    for frame in range(high, low - 1, -1):
        if speech[frame] == 1 and speech[frame - 1] == 0:
            heard = frame * FRAME
            return heard if floor is None or heard >= floor else start
    return start


def _letters(word: str) -> int:
    return sum(char.isalpha() for char in word)


class CaptionsError(Exception):
    """The picture or its text could not be read; the sync goes on without captions."""


# Reads the captions of the `holes` (seconds) of a video into `output`, in the reference's language.
type CaptionsRunner = Callable[
    [Path, Sequence[tuple[float, float]], Language | None, Path, threading.Event | None], None
]


def captions_runner(ffmpeg: Path, tesseract: Path) -> CaptionsRunner:
    """The reader of burned-in captions, with ffmpeg for the frames and Tesseract for the text. A video with no hole
    reads nothing and keeps no caption. Raises `CaptionsError` where either program fails."""

    def run(
        video: Path,
        holes: Sequence[tuple[float, float]],
        language: Language | None,
        output: Path,
        cancel: threading.Event | None,
    ) -> None:
        code = tesseract_code(language)

        def frames(start: float, end: float) -> bytes:
            return read_frames(
                ffmpeg, video, start, end, rate=RATE, bottom=BOTTOM, width=WIDTH, height=HEIGHT, cancel=cancel
            )

        def read(image: bytes) -> list[tuple[str, float]]:
            return read_words(tesseract, image, code, cancel=cancel)

        try:
            found = read_captions(widened(holes), frames, read) if holes else []
        except (FramesError, ReadError) as error:
            raise CaptionsError(str(error)) from error
        write_cues(output, found, language=language)

    return run
