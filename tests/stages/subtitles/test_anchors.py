"""Meaning anchors with a stand-in model: a text's meaning is the words `wN` it holds, so a line and a cue with the
same word mean the same. The pairs keep both files in order, a frame-rate change is found from the pairs' times, a
step in their levels cuts the subtitle in pieces, a wrong pair is dropped, and too few pairs are not trusted."""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from pathlib import Path

import numpy as np
import pytest

from showrunner.core.cue import Cue
from showrunner.core.language import Language
from showrunner.stages.subtitles.anchors import (
    Anchors,
    align,
    anchors,
    covers,
    read_anchors,
    text_of,
    write_anchors,
)

_SIZE = 2000


def embed(texts: Sequence[str]) -> np.ndarray:
    found = np.zeros((len(texts), _SIZE), np.float32)
    for row, text in enumerate(texts):
        for word in re.findall(r"w(\d+)", text):
            found[row, int(word)] += 1.0
        found[row] /= max(float(np.linalg.norm(found[row])), 1e-9)
    return found


def cues(words: Sequence[int], at: Sequence[float]) -> list[Cue]:
    return [Cue(start, start + 1.5, f"w{word}") for word, start in zip(words, at, strict=True)]


def episode(count: int = 300) -> list[float]:
    """Cue starts about 4 s apart over 20 minutes, not quite even."""
    return [30.0 + 4.0 * k + 0.3 * ((k * 7) % 5) / 5 for k in range(count)]


def made(lines: list[Cue], reference: list[Cue]) -> Anchors:
    return anchors(lines, reference, embed, "digest")


def test_the_pairs_keep_both_files_in_order_and_leave_out_what_has_no_partner() -> None:
    score = np.array([[0.9, 0.1, 0.1], [0.1, 0.1, 0.95], [0.1, 0.9, 0.1]])
    # Line 2 says what cue 1 says, but before it come line 1 and cue 2: only one of the two crossing pairs is kept.
    assert align(score) == [(0, 0), (1, 2)]


def test_a_line_said_over_two_cues_and_two_lines_over_one_cue_pair_whole() -> None:
    reference = [Cue(10, 11, "w1"), Cue(11, 12, "w2"), Cue(13, 14, "w3"), Cue(20, 21, "w4 w5")]
    lines = [Cue(10, 12, "w1 w2"), Cue(13, 14, "w3"), Cue(20, 20.5, "w4"), Cue(20.5, 21, "w5")]
    found = made(lines, reference)
    assert [pair[:2] for pair in found.pairs] == [(0, 0), (1, 2), (2, 3)]
    assert (found.alone, found.matched) == ((), 4)


def test_a_line_with_no_partner_is_alone() -> None:
    at = episode(40)
    lines = cues(range(40), at)
    lines[10] = Cue(lines[10].start, lines[10].end, "w1999")
    assert made(lines, cues(range(40), at)).alone == (10,)


def test_a_file_timed_for_25_frames_against_23976_is_stretched_back() -> None:
    at = episode()
    found = made(cues(range(300), [t * 23.976 / 25 for t in at]), cues(range(300), at))
    assert found.rates == (25.0, 23.976)
    assert found.stretch == pytest.approx(25 / 23.976)
    assert len(found.pieces) == 1
    assert found.trusted


def test_the_videos_frame_rate_says_which_change_to_25_frames_it_is() -> None:
    at = episode()
    lines, reference = cues(range(300), [t * 23.976 / 25 for t in at]), cues(range(300), at)
    for rate, rates in ((23.976, (25.0, 23.976)), (24.0, (25.0, 24.0))):
        found = anchors(lines, reference, embed, "digest", frame_rate=rate)
        assert found.rates == rates
        assert found.scale == pytest.approx(rates[0] / rates[1])
    # A rate that matches no change in the subtitle's direction leaves it to the fit.
    assert anchors(lines, reference, embed, "digest", frame_rate=29.97).rates == (25.0, 23.976)


def test_no_change_and_24_to_23976_are_left_to_the_engine() -> None:
    at = episode()
    assert made(cues(range(300), at), cues(range(300), at)).rates is None
    found = made(cues(range(300), [t / 1.001 for t in at]), cues(range(300), at))
    assert found.rates is None
    # The stretch the pieces were cut under is kept all the same.
    assert min(abs(found.scale - scale) for scale in (1.0, 24 / 23.976, 23.976 / 24)) < 1e-9


def test_a_step_in_the_levels_cuts_the_subtitle_where_it_is() -> None:
    at = episode()
    lines = cues(range(300), [t - (0.0 if k < 150 else 3.0) for k, t in enumerate(at)])
    found = made(lines, cues(range(300), at))
    assert [(piece.first, piece.last, piece.level) for piece in found.pieces] == [(0, 149, 0.0), (150, 299, 3.0)]


def test_a_pair_far_off_its_neighbours_is_dropped_as_wrong() -> None:
    at = episode()
    reference = cues(range(300), at)
    reference[100] = Cue(at[100] + 6.0, at[100] + 7.0, "w100")
    assert len(made(cues(range(300), at), reference).pieces) == 1


def test_too_few_pairs_are_not_trusted() -> None:
    at = episode(60)
    lines = cues([*range(20), *range(1000, 1040)], at)
    found = made(lines, cues(range(60), at))
    assert (found.matched, found.trusted) == (20, False)
    # Pairs enough, but scattered in time, as against another episode.
    scattered = [(k * 37) % 60 * 20.0 for k in range(60)]
    assert not made(cues(range(60), scattered), cues(range(60), at)).trusted


def test_the_text_is_the_words_alone() -> None:
    assert text_of(Cue(0, 1, "- {\\i1}Hello{\\i0} [door]\n- <b>there</b>")) == "Hello there"


def test_the_languages_of_the_model() -> None:
    assert covers(Language("tur"))
    assert covers(Language("nob"))
    assert covers(Language("eng"))
    assert not covers(Language("haw"))


def test_anchors_are_kept_and_read_back(tmp_path: Path) -> None:
    at = episode()
    found = made(cues(range(300), [t * 23.976 / 25 for t in at]), cues(range(300), at))
    write_anchors(tmp_path / "a.json", found)
    assert read_anchors(tmp_path / "a.json") == found
    assert read_anchors(tmp_path / "missing.json") is None
    # A file kept before the cuts were left out still opens.
    raw = json.loads((tmp_path / "a.json").read_text(encoding="utf-8"))
    (tmp_path / "old.json").write_text(json.dumps({**raw, "cuts": [751.4]}), encoding="utf-8")
    assert read_anchors(tmp_path / "old.json") == found
