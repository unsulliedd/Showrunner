"""A subtitle laid part by part: each part moved by its own level, a paired line far from it by its own offset, the
lines between two offsets given to the side whose cues they fall on, and lines a cut leaves no room for spread between
their neighbours, none dropped."""

from __future__ import annotations

import pytest

from showrunner.core.cue import Cue
from showrunner.stages.subtitles.parts import joined, lay, off_pairs, onto_voice


def lines(starts: list[float]) -> list[Cue]:
    return [Cue(at, at + 1.0, f"line {k}") for k, at in enumerate(starts)]


def test_steps_under_half_a_second_are_joined_into_one_part() -> None:
    runs = [[(0, 1.0), (1, 1.1)], [(2, 1.3), (3, 1.4)], [(4, 5.0)]]
    assert joined(runs) == [[(0, 1.0), (1, 1.1), (2, 1.3), (3, 1.4)], [(4, 5.0)]]


def test_each_part_is_moved_by_its_own_level_and_the_parts_say_where_they_lie() -> None:
    given = lines([10.0, 20.0, 30.0, 40.0, 50.0, 60.0])
    groups = [[(0, 2.0), (1, 2.1), (2, 1.9)], [(3, -3.0), (4, -3.1), (5, -2.9)]]
    laid = lay(given, groups, 1.0, [], ())
    assert [cue.start for cue in laid.cues] == pytest.approx([12.0, 22.0, 32.0, 37.0, 47.0, 57.0])
    assert laid.parts == ((12.0, 33.0, 2.0), (37.0, 58.0, -3.0))
    assert laid.spread == 0


def test_a_stretch_applies_before_the_levels() -> None:
    laid = lay(lines([100.0, 200.0]), [[(0, 1.0), (1, 1.0)]], 1.5, [], ())
    assert [cue.start for cue in laid.cues] == pytest.approx([151.0, 301.0])
    assert laid.cues[0].end == pytest.approx(152.5)


def test_a_paired_line_far_from_its_part_keeps_its_own_offset() -> None:
    # Line 2 is a short scene of its own, 25 s later than the rest of its part.
    groups = [[(0, 2.0), (1, 2.0), (2, 27.0), (3, 2.0)]]
    laid = lay(lines([10.0, 20.0, 30.0, 40.0]), groups, 1.0, [], ())
    assert [cue.start for cue in laid.cues] == pytest.approx([12.0, 22.0, 57.0, 42.0])


def test_the_lines_between_two_parts_go_to_the_side_whose_cues_they_fall_on() -> None:
    given = lines([10.0, 20.0, 30.0, 40.0, 50.0, 60.0])
    groups = [[(0, 0.0), (1, 0.0)], [(4, 5.0), (5, 5.0)]]
    # Line 2's cue is where the first part leaves it, line 3's where the second puts it.
    spoken = [Cue(30.0, 31.0, "two"), Cue(45.0, 46.0, "three")]
    laid = lay(given, groups, 1.0, spoken, ())
    assert [cue.start for cue in laid.cues] == pytest.approx([10.0, 20.0, 30.0, 45.0, 55.0, 65.0])
    # With nothing to tell by, the cut falls in the middle, as the anchors put it.
    laid = lay(given, groups, 1.0, [], ())
    assert [cue.start for cue in laid.cues][2:4] == pytest.approx([30.0, 45.0])


def test_the_lines_given_to_one_side_of_a_cut_are_kept_with_the_offset_either_side() -> None:
    given = lines([10.0, 20.0, 30.0, 40.0, 50.0, 60.0])
    laid = lay(given, [[(0, 0.0), (1, 0.0)], [(4, 5.0), (5, 5.0)]], 1.0, [], ())
    assert laid.guessed == ((2, 0.0, 5.0), (3, 0.0, 5.0))
    # Lines between two pairs of one part are not guessed.
    assert lay(given, [[(0, 0.0), (5, 0.0)]], 1.0, [], ()).guessed == ()


def voice(*spans: tuple[float, float], length: float = 100.0) -> bytes:
    marks = bytearray(round(length * 100))
    for start, end in spans:
        marks[round(start * 100) : round(end * 100)] = b"\x01" * (round(end * 100) - round(start * 100))
    return bytes(marks)


# Line 2 lies in silence at 30-31 s; the offsets either side put it at 30 s (earlier part) and 35 s (later part).
LAID = lines([10.0, 20.0, 30.0, 45.0])
GUESSED = [(2, 0.0, 5.0)]


def test_a_guessed_line_in_silence_moves_onto_the_voice_next_to_it() -> None:
    found = onto_voice(LAID, LAID, 1.0, GUESSED, voice((34.0, 40.0)))
    assert (found[2].start, found[2].end) == pytest.approx((34.0, 35.0))
    assert found[:2] + found[3:] == LAID[:2] + LAID[3:]
    # The voice before it is nearer: its end goes onto that voice's last frame.
    found = onto_voice(LAID, LAID, 1.0, [(2, -5.0, 0.0)], voice((25.0, 29.0), (50.0, 52.0)))
    assert (found[2].start, found[2].end) == pytest.approx((28.0, 29.0))


def test_a_guessed_line_stays_where_the_voice_is_out_of_reach_or_taken() -> None:
    # Past where the later offset puts it, by more than the margin.
    assert onto_voice(LAID, LAID, 1.0, GUESSED, voice((36.0, 40.0))) == LAID
    # The voice is the next line's.
    taken = [*LAID[:3], Cue(34.5, 36.0, "line 3")]
    assert onto_voice(taken, taken, 1.0, GUESSED, voice((34.0, 40.0))) == taken


def test_only_a_guessed_line_wholly_in_silence_moves() -> None:
    # On voice already.
    assert onto_voice(LAID, LAID, 1.0, GUESSED, voice((30.5, 40.0))) == LAID
    # Not guessed: a line between two pairs of one part keeps its place.
    assert onto_voice(LAID, LAID, 1.0, [], voice((34.0, 40.0))) == LAID


def test_lines_a_cut_leaves_no_room_for_are_spread_between_their_neighbours_and_counted() -> None:
    # The video lacks a scene of the subtitle: the second part comes back 30 s.
    given = lines([10.0, 20.0, 30.0, 40.0, 50.0, 60.0, 70.0])
    groups = [[(0, 0.0), (1, 0.0)], [(5, -30.0), (6, -30.0)]]
    laid = lay(given, groups, 1.0, [], ())
    starts = [cue.start for cue in laid.cues]
    assert len(laid.cues) == len(given)
    assert starts[:2] == pytest.approx([10.0, 20.0])
    assert starts[5:] == pytest.approx([30.0, 40.0])
    assert starts == sorted(starts)
    assert all(21.0 <= start < 30.0 for start in starts[2:5])
    assert laid.spread == 3


def test_a_split_whose_sides_cross_is_spread_in_order_and_counted() -> None:
    # The later part is 5 s back, more than the 3 s between the lines between: the split after line 2 would start
    # line 3 at 21 s, before line 2 at 23 s.
    given = lines([10.0, 20.0, 23.0, 26.0, 40.0, 50.0])
    groups = [[(0, 0.0), (1, 0.0)], [(4, -5.0), (5, -5.0)]]
    laid = lay(given, groups, 1.0, [], ())
    assert [cue.start for cue in laid.cues] == pytest.approx([10.0, 20.0, 21.0, 28.0, 35.0, 45.0])
    assert laid.spread == 2
    assert laid.guessed == ()


def test_a_split_that_keeps_its_order_is_not_spread() -> None:
    laid = lay(lines([10.0, 20.0, 30.0, 40.0, 50.0, 60.0]), [[(0, 0.0), (1, 0.0)], [(4, 5.0), (5, 5.0)]], 1.0, [], ())
    assert laid.spread == 0


def test_lines_between_overlapping_paired_lines_are_spread_between_their_starts() -> None:
    # Line 1 runs to 30 s and line 4 is laid at 25 s, inside it.
    given = [Cue(10.0, 11.0, "0"), Cue(20.0, 30.0, "1"), *lines([40.0, 50.0, 60.0, 70.0])[:4]]
    groups = [[(0, 0.0), (1, 0.0)], [(4, -35.0), (5, -35.0)]]
    starts = [cue.start for cue in lay(given, groups, 1.0, [], ()).cues]
    assert starts[2:4] == pytest.approx([20.0 + 5.0 / 3, 20.0 + 10.0 / 3])
    assert starts == sorted(starts)


def test_lines_left_out_are_not_laid() -> None:
    groups = [[(0, 1.0), (2, 1.0)]]
    laid = lay(lines([10.0, 20.0, 30.0]), groups, 1.0, [], {1})
    assert laid.numbers == (0, 2)
    assert [cue.start for cue in laid.cues] == pytest.approx([11.0, 31.0])


def moved(cue: Cue, by: float) -> Cue:
    return Cue(cue.start + by, cue.end + by, cue.text)


def test_each_piece_is_said_with_how_far_its_lines_lie_from_their_pairs() -> None:
    given = lines([10.0 * k for k in range(1, 21)])
    groups = [[(k, 2.0) for k in range(10)], [(k, -3.0) for k in range(10, 20)]]
    # The first piece placed 1.5 s past its pairs, the second 0.9 s short of them.
    placed = [moved(cue, 3.5 if k < 10 else -3.9) for k, cue in enumerate(given)]
    assert off_pairs(placed, given, groups, 1.0, ()) == ((13.5, 104.5, -1.5), (106.1, 197.1, 0.9))
    # A stretch applies before the pairs' offsets.
    stretched = [Cue(cue.start * 2.0 + 2.0, cue.end * 2.0 + 2.0, cue.text) for cue in given[:10]]
    assert off_pairs(stretched, given[:10], groups[:1], 2.0, ())[0][2] == 0.0


def test_a_few_lines_far_off_inside_a_piece_that_lies_right_are_said_on_their_own() -> None:
    given = lines([10.0 * k for k in range(1, 31)])
    groups = [[(k, 0.0) for k in range(30)]]
    placed = [moved(cue, -30.0 if 12 <= k < 18 else 0.0) for k, cue in enumerate(given)]
    piece, run = off_pairs(placed, given, groups, 1.0, ())
    assert piece[2] == 0.0
    assert run == (100.0, 151.0, 30.0)
    # Lines the sync did not place are not compared.
    assert off_pairs(placed, given, groups, 1.0, set(range(12, 18))) == ((10.0, 301.0, 0.0),)
    # A piece already off says its runs too.
    far = [moved(cue, 5.0) for cue in placed]
    assert len(off_pairs(far, given, groups, 1.0, ())) == 1
