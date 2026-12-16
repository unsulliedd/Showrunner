"""Burned-in captions: read in the holes of a reference, and the lines said there laid on them."""

from __future__ import annotations

from dataclasses import replace

import numpy as np

from showrunner.core.cue import Cue
from showrunner.stages.subtitles import captions
from showrunner.stages.subtitles.captions import (
    FEWEST,
    HEIGHT,
    RATE,
    VOICE_BEFORE,
    WIDTH,
    caption_text,
    held,
    onto_captions,
    picture,
    read_captions,
    text_mask,
    top,
    widened,
)
from showrunner.stages.subtitles.starts import FRAME


def frame(text: bool, at: int = 0) -> np.ndarray:
    """A grey frame, with outlined white text (a bright bar in a dark box) where `text`, moved `at` pixels right."""
    shot = np.full((HEIGHT, WIDTH), 120, np.uint8)
    if text:
        shot[150:210, 600 + at : 1300 + at] = 20
        shot[165:195, 610 + at : 1290 + at] = 255
    return shot


def test_the_holes_are_read_a_little_wider_and_overlapping_ones_once() -> None:
    assert widened([(10.0, 20.0), (23.0, 30.0), (50.0, 60.0)]) == [(8.0, 32.0), (48.0, 62.0)]
    assert widened([(1.0, 3.0)]) == [(0.0, 5.0)]


def test_outlined_white_text_is_text_and_a_plain_bright_picture_is_not() -> None:
    assert text_mask(frame(True)).sum() > 1500
    assert text_mask(frame(False)).sum() == 0
    bright = np.full((HEIGHT, WIDTH), 255, np.uint8)
    assert text_mask(bright).sum() == 0


def test_a_caption_is_text_that_holds_still_for_two_frames_or_more() -> None:
    shots = [frame(False), frame(True), frame(True), frame(False), frame(True), frame(True), frame(True, at=400)]
    masks = [text_mask(shot) for shot in shots]
    # The text moved far at the last frame: a new run of one frame, left out; the first frame of text alone too.
    assert held(masks, 1500) == [(1, 2), (4, 5)]


def test_a_caption_needs_letters_read_with_high_confidence() -> None:
    assert caption_text([("Two.", 95.0)]) == "Two."
    assert caption_text([("i", 89.0), ("a", 86.0), ("oN,", 41.0)]) == ""
    assert caption_text([("=", 94.0), ("~", 77.0)]) == ""
    # Words read badly, or with no letter, are left out of a caption that holds.
    assert caption_text([("Hello,", 93.0), ("ee", 22.0), ("|", 95.0), ("there.", 96.0)]) == "Hello, there."


def test_the_picture_read_is_the_text_dark_on_light_cut_to_its_rows() -> None:
    image = picture(text_mask(frame(True)))
    assert image is not None
    header, pixels = image.split(b"\n", 1)
    width, height = map(int, header.split()[1:3])
    assert (width, height) == (WIDTH, len(pixels) // WIDTH)
    assert 30 <= height <= 100
    assert set(pixels) == {0, 255}
    assert picture(text_mask(frame(False))) is None


def test_captions_are_read_with_their_times_and_a_repeat_is_one() -> None:
    shown = [False, True, True, True, False, False, True, True, False]

    def frames(start: float, end: float) -> bytes:
        count = round((end - start) * RATE)
        return b"".join(frame(shown[index] if index < len(shown) else False).tobytes() for index in range(count))

    texts = iter([[("Hello.", 96.0)], [("Hello.", 96.0)]])
    found = read_captions([(100.0, 102.25)], frames, lambda image: next(texts))
    assert found == [Cue(100.25, 101.0, "Hello."), Cue(101.5, 102.0, "Hello.")]


def caption(start: float, end: float) -> Cue:
    """A caption of its own words, numbered by its start."""
    return Cue(start, end, f"Words said at {start:g}.")


HOLE = ((100.0, 120.0),)


def test_the_lines_of_a_hole_are_laid_on_its_captions_and_shown_at_the_top() -> None:
    cues = [Cue(90.0, 92.0, "Before."), Cue(101.0, 103.0, "Words said here."), Cue(104.5, 106.5, "Words said here.")]
    shown = [caption(101.5, 103.5), caption(105.0, 107.0)]
    placed, count, _ = onto_captions(cues, {1, 2}, shown, HOLE, None, 1.5)
    assert count == 2
    assert placed[0] == cues[0]
    assert [(cue.start, cue.end) for cue in placed[1:]] == [(101.5, 103.5), (105.0, 107.0)]
    assert [cue.text for cue in placed[1:]] == ["{\\an8}Words said here."] * 2


def test_two_lines_on_one_caption_share_it_by_their_letters() -> None:
    cues = [Cue(101.0, 102.0, "Words said"), Cue(102.0, 103.0, "here.")]
    placed, *_ = onto_captions(cues, {0, 1}, [caption(101.0, 104.0), caption(110.0, 112.0)], HOLE, None, 1.5)
    assert placed[0].start == 101.0
    assert placed[0].end == placed[1].start
    assert 101.0 < placed[1].start < 104.0
    assert placed[1].end == 104.0


def test_a_hole_with_a_lone_caption_or_a_line_on_none_stays_as_it_is() -> None:
    cues = [Cue(101.0, 103.0, "Words said here."), Cue(116.0, 117.0, "Benny!")]
    assert onto_captions(cues, {0, 1}, [caption(101.5, 103.5)], HOLE, None, 1.5) == (cues, 0, 0)
    assert FEWEST == 2
    # Two captions, but the second line lies by neither: it keeps its place.
    placed, count, _ = onto_captions(cues, {0, 1}, [caption(101.5, 103.5), caption(104.0, 106.0)], HOLE, None, 1.5)
    assert (count, placed[1]) == (1, cues[1])
    # A line not said in a hole is never moved.
    assert onto_captions(cues, set(), [caption(101.5, 103.5), caption(104.0, 106.0)], HOLE, None, 1.5) == (cues, 0, 0)


def test_a_line_starts_where_its_voice_starts_just_before_its_caption() -> None:
    speech = bytearray(12000)
    voice = round(101.2 / FRAME)
    speech[voice : voice + 150] = b"\x01" * 150
    cues = [Cue(101.0, 103.0, "Words said here."), Cue(104.5, 106.5, "Words said here.")]
    shown = [caption(101.5, 103.5), caption(105.0, 107.0)]
    placed, *_ = onto_captions(cues, {0, 1}, shown, HOLE, bytes(speech), 1.5)
    assert round(placed[0].start, 2) == 101.2
    # The voice before the second caption starts further back than `VOICE_BEFORE`: the caption's start stays.
    speech[round((105.0 - VOICE_BEFORE - 0.2) / FRAME) : round(105.2 / FRAME)] = b"\x01" * round(
        (VOICE_BEFORE + 0.4) / FRAME
    )
    placed, *_ = onto_captions(cues, {0, 1}, shown, HOLE, bytes(speech), 1.5)
    assert placed[1].start == 105.0


def test_a_line_that_gives_its_own_place_keeps_it() -> None:
    assert top("{\\an7}Left") == "{\\an7}Left"
    assert top("Said") == "{\\an8}Said"


def test_the_runner_writes_no_caption_and_reads_no_frame_without_a_hole(tmp_path, monkeypatch) -> None:
    from pathlib import Path

    from showrunner.core.cue import read_cues

    called: list[str] = []
    monkeypatch.setattr(captions, "read_frames", lambda *args, **kwargs: called.append("frames") or b"")
    output = tmp_path / "captions.srt"
    captions.captions_runner(Path("ffmpeg"), Path("tesseract"))(Path("v.mkv"), [], None, output, None)
    assert (called, read_cues(output)) == ([], [])


def test_a_hole_whose_lines_would_fall_out_of_order_stays_and_no_line_outside_it_moves() -> None:
    # The line after the hole starts before where the second line's caption would put it.
    cues = [Cue(101.0, 103.0, "Words said here."), Cue(104.5, 106.0, "Words said here."), Cue(104.8, 107.0, "After.")]
    shown = [caption(101.5, 103.5), Cue(105.0, 107.0, "Other words here.")]
    assert onto_captions(cues, {0, 1}, shown, HOLE, None, 1.5) == (cues, 0, 0)
    # In order, the last line ends by the next line's start, which keeps its own.
    cues[2] = Cue(106.5, 108.0, "After.")
    placed, count, _ = onto_captions(cues, {0, 1}, shown, HOLE, None, 1.5)
    assert (count, placed[1].end, placed[2]) == (2, 106.5, cues[2])
    # One text read twice is one caption: too few.
    assert onto_captions(cues, {0, 1}, [caption(101.5, 103.5), caption(105.0, 107.0)], HOLE, None, 1.5)[1] == 2
    twice = [caption(101.5, 103.5), replace(caption(101.5, 103.5), start=105.0, end=107.0)]
    assert onto_captions(cues, {0, 1}, twice, HOLE, None, 1.5)[1] == 0


def test_a_hole_without_captions_is_laid_on_the_sentences_heard_there_and_left_at_the_bottom() -> None:
    cues = [Cue(90.0, 92.0, "Before."), Cue(101.0, 103.0, "Words said here."), Cue(104.5, 106.5, "Words said here.")]
    heard = [caption(101.5, 103.5), caption(105.0, 107.0)]
    placed, captioned, said = onto_captions(cues, {1, 2}, [], HOLE, None, 1.5, heard)
    assert (captioned, said) == (0, 2)
    assert [(cue.start, cue.end) for cue in placed[1:]] == [(101.5, 103.5), (105.0, 107.0)]
    assert [cue.text for cue in placed[1:]] == ["Words said here."] * 2
    # Captions there come first: the heard sentences are only for a hole without them.
    placed, captioned, said = onto_captions(cues, {1, 2}, heard, HOLE, None, 1.5, heard)
    assert (captioned, said) == (2, 0)
    # One sentence heard is as few as one caption read.
    assert onto_captions(cues, {1, 2}, [], HOLE, None, 1.5, heard[:1]) == (cues, 0, 0)
