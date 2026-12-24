"""Shifted stretches laid over a sync's lines: together, each line once, never past a neighbour, only on the result they
were made on; and the edits, which go with their lines."""

from __future__ import annotations

from itertools import pairwise

from showrunner.core.cue import Cue
from showrunner.stages.subtitles.edits import Anchor, Edit, MovedEdit, lay
from showrunner.stages.subtitles.shifts import Shift, follow, lay_shifts, make_shift

LINES = [Cue(10.0 * n, 10.0 * n + 2.0, f"Line {n}") for n in range(1, 9)]


def shift(lines: set[int], by: float, cues: list[Cue] = LINES) -> Shift:
    made = make_shift(cues, lines, 0.0, 100.0, by, False)
    assert made is not None
    return made


def starts(cues: list[Cue], *shifts: Shift) -> list[float]:
    return [cue.start for cue in lay_shifts(cues, shifts).cues]


def test_a_shift_moves_its_lines_and_no_other() -> None:
    laid = lay_shifts(LINES, [shift({1, 2}, 1.2)])
    assert [c.start for c in laid.cues][:5] == [10.0, 21.2, 31.2, 40.0, 50.0]
    assert laid.cues[1].end == 23.2
    assert laid.owners[:4] == (None, 0, 0, None)


def test_neighbouring_stretches_shifted_alike_move_as_one() -> None:
    close = [Cue(n, n + 0.9, f"Line {n}") for n in range(1, 7)]
    assert starts(close, shift({0, 1, 2}, 2.0, close), shift({3, 4, 5}, 2.0, close)) == [3, 4, 5, 6, 7, 8]


def test_a_line_at_an_edge_stops_at_its_neighbour_and_keeps_its_length() -> None:
    close = [Cue(1.0, 2.0, "a"), Cue(3.0, 4.0, "b"), Cue(4.5, 5.0, "c"), Cue(5.5, 6.0, "d")]
    later = lay_shifts(close, [shift({0, 1, 2}, 3.0, close)]).cues
    assert [(c.start, c.end) for c in later] == [(3.0, 4.0), (4.0, 5.0), (5.0, 5.5), (5.5, 6.0)]
    earlier = lay_shifts(close, [shift({1, 2, 3}, -3.0, close)]).cues
    assert [(c.start, c.end) for c in earlier] == [(1.0, 2.0), (2.0, 3.0), (3.0, 3.5), (3.5, 4.0)]
    # Two stretches moving at each other meet without crossing.
    met = lay_shifts(close, [shift({0, 1}, 3.0, close), shift({2, 3}, -3.0, close)]).cues
    assert all(a.end <= b.start for a, b in pairwise(met))
    assert lay_shifts(close, [shift({0}, -3.0, close)]).cues[0].start == 0.0


def test_two_stretches_that_overlap_move_no_line_twice() -> None:
    laid = lay_shifts(LINES, [shift({1, 2, 3}, 1.0), shift({3, 4}, 1.5)])
    assert laid.moves[1:5] == (1.0, 1.0, 1.0, 1.5)


def test_a_shift_is_laid_only_where_its_lines_still_are() -> None:
    made = shift({1, 2, 3}, 1.2)
    reworded = [Cue(c.start + 0.02, c.end, c.text + "!") for c in LINES]
    assert lay_shifts(reworded, [made]).laid == (True,)
    again = [Cue(c.start + 0.4, c.end + 0.4, c.text) for c in LINES]
    assert lay_shifts(again, [made]).laid == (False,)
    assert not any(lay_shifts(again, [made]).moves)
    # A line put back between the shifted ones moves with them.
    more = sorted([*LINES, Cue(25.0, 26.0, "Back")], key=lambda cue: cue.start)
    assert lay_shifts(more, [made]).moves[1:5] == (1.2, 1.2, 1.2, 1.2)


def test_edits_go_with_their_lines_and_come_back() -> None:
    twins = [Cue(10.0, 10.5, "Yes."), Cue(11.2, 11.7, "Yes."), Cue(14.0, 15.0, "No."), Cue(20.0, 21.0, "Far.")]
    edits = [Edit((Anchor(11.2, 11.7, "Yes."),), (Cue(11.2, 12.0, "Yes!"),)), Edit((Anchor(20.0, 21.0, "Far."),), ())]
    before, after = lay_shifts(twins, []), lay_shifts(twins, [shift({0, 1, 2}, 1.2, twins)])
    moved = follow(edits, twins, before, after, resplit=False)
    laid = lay(after.cues, moved)
    assert laid.unmatched == ()
    assert [(c.start, c.end, c.text) for c in laid.cues] == [
        (11.2, 11.7, "Yes."),
        (12.4, 13.2, "Yes!"),
        (15.2, 16.2, "No."),
    ]
    assert follow(moved, twins, after, before, resplit=False) == edits


def test_an_edit_before_a_re_split_finds_its_line_where_it_went_or_stayed_and_never_a_twin() -> None:
    edit = Edit((Anchor(20.0, 22.0, "Line 2"),), (Cue(20.0, 22.5, "Line two"),))
    before, after = lay_shifts(LINES, []), lay_shifts(LINES, [shift({0, 1, 2}, 3.0)])
    moved = follow([edit], LINES, before, after, resplit=True)
    assert isinstance(moved[0], MovedEdit)
    for start in (20.1, 23.4):  # the reference's cue it stayed on, or the one it went to
        laid = lay([Cue(start, start + 2.0, "Line 2")], moved)
        assert [(c.start, round(c.end, 3), c.text) for c in laid.cues] == [(start, round(start + 2.5, 3), "Line two")]
    both = [Cue(20.0, 21.0, "Line 2"), Cue(23.0, 24.0, "Line 2")]
    assert lay(both, moved).unmatched == (0,)
    assert follow(moved, LINES, after, before, resplit=True) == [edit]
