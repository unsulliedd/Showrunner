"""A subtitle laid part by part: each part moved by its own level, a paired line far from it by its own offset, the
lines between two offsets given to the side whose cues they fall on, and lines a cut leaves no room for spread between
their neighbours, none dropped."""

from __future__ import annotations

import pytest

from showrunner.core.cue import Cue
from showrunner.stages.subtitles.parts import joined, lay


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


def test_lines_left_out_are_not_laid() -> None:
    groups = [[(0, 1.0), (2, 1.0)]]
    laid = lay(lines([10.0, 20.0, 30.0]), groups, 1.0, [], {1})
    assert laid.numbers == (0, 2)
    assert [cue.start for cue in laid.cues] == pytest.approx([11.0, 31.0])
