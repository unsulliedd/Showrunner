"""The edit layer's laying, its rerun matching and the line actions."""

from __future__ import annotations

from showrunner.core.cue import Cue
from showrunner.stages.subtitles.edits import (
    Anchor,
    Edit,
    act,
    delete,
    edit_text,
    lay,
    merge,
    move_end,
    move_start,
    revert,
    split,
    words_to_next,
    words_to_previous,
)

BASE = [
    Cue(1.0, 2.0, "One."),
    Cue(2.5, 4.0, "Two and the rest"),
    Cue(4.1, 5.0, "[laughter]"),
    Cue(6.0, 7.0, "Four."),
]


def texts(edits: list[Edit], base: list[Cue] = BASE) -> list[str]:
    return [cue.text for cue in lay(base, edits).cues]


def test_an_edit_takes_the_place_of_its_line_and_the_rest_stay() -> None:
    edits = act([], lay(BASE, []), 0, 0, edit_text("Uno."))
    assert edits is not None
    assert texts(edits) == ["Uno.", "Two and the rest", "[laughter]", "Four."]
    assert lay(BASE, edits).lines[0].edit == 0


def test_after_a_rerun_an_edit_finds_its_line_by_text_and_a_start_within_half_a_second() -> None:
    edits = act([], lay(BASE, []), 3, 3, edit_text("Cuatro."))
    assert edits is not None
    moved = [*BASE[:3], Cue(6.4, 7.2, "Four.")]
    assert texts(edits, moved)[-1] == "Cuatro."
    too_far = [*BASE[:3], Cue(6.6, 7.2, "Four.")]
    layered = lay(too_far, edits)
    assert ([c.text for c in layered.cues][-1], layered.unmatched) == ("Four.", (0,))


def test_the_nearest_line_wins_when_several_match_and_a_line_is_claimed_once() -> None:
    base = [Cue(1.0, 1.5, "Yes."), Cue(1.3, 1.8, "Yes."), Cue(5.0, 6.0, "No.")]
    first = Edit((Anchor(1.25, 1.8, "Yes."),), (Cue(1.3, 1.8, "Yes!"),))
    second = Edit((Anchor(1.35, 1.8, "Yes."),), (Cue(1.3, 1.8, "Yes?"),))
    layered = lay(base, [first, second])
    assert [c.text for c in layered.cues] == ["Yes?", "Yes!", "No."]
    third = Edit((Anchor(1.3, 1.8, "Yes."),), (Cue(1.3, 1.8, "Again"),))
    assert lay(base, [first, second, third]).unmatched == (2,)


def test_a_merge_holds_only_where_both_lines_are_found_next_to_each_other() -> None:
    edits = act([], lay(BASE, []), 1, 2, merge)
    assert edits is not None
    assert texts(edits) == ["One.", "Two and the rest\n[laughter]", "Four."]
    apart = [BASE[0], BASE[1], Cue(4.05, 4.09, "inserted"), BASE[2], BASE[3]]
    layered = lay(apart, edits)
    assert layered.unmatched == (0,)
    assert [c.text for c in layered.cues] == [c.text for c in apart]


def test_moving_words_keeps_both_times_and_an_emptied_line_goes() -> None:
    edits = act([], lay(BASE, []), 1, 2, words_to_next(len("Two and")))
    assert edits is not None
    laid = lay(BASE, edits).cues
    assert [(c.start, c.end, c.text) for c in laid[1:3]] == [(2.5, 4.0, "Two and"), (4.1, 5.0, "the rest [laughter]")]
    back = act(edits, lay(BASE, edits), 1, 2, words_to_previous(len("the rest")))
    assert back is not None
    assert texts(back)[1:3] == ["Two and the rest", "[laughter]"]
    assert back == []  # as the steps made them, so no edit is left
    gone = act([], lay(BASE, []), 0, 1, words_to_previous(len("Two and the rest")))
    assert gone is not None
    assert texts(gone)[:2] == ["One. Two and the rest", "[laughter]"]


def test_a_split_shares_the_time_by_characters_and_keeps_the_gap() -> None:
    edits = act([], lay(BASE, []), 1, 1, split(len("Two and")))
    assert edits is not None
    one, two = lay(BASE, edits).cues[1:3]
    assert (one.text, two.text, one.start, two.end) == ("Two and", "the rest", 2.5, 4.0)
    assert round(two.start - one.end, 3) == 0.08
    assert one.end - one.start < two.end - two.start + 0.2


def test_the_end_stops_at_the_next_start_less_the_gap_and_never_touches_it() -> None:
    layered = lay(BASE, [])
    edits = act([], layered, 1, 1, move_end(0.1, BASE[2]))
    assert edits is not None
    assert lay(BASE, edits).cues[1].end == 4.02
    stuck = act(edits, lay(BASE, edits), 1, 1, move_end(0.1, BASE[2]))
    assert stuck is None
    shorter = act([], layered, 0, 0, move_end(-5.0, BASE[1]))
    assert shorter is not None
    assert lay(BASE, shorter).cues[0].end == 1.1


def test_the_start_stops_at_the_previous_end_plus_the_gap() -> None:
    edits = act([], lay(BASE, []), 2, 2, move_start(-0.1, BASE[1]))
    assert edits is not None
    assert lay(BASE, edits).cues[2].start == 4.08
    assert act(edits, lay(BASE, edits), 2, 2, move_start(-0.1, BASE[1])) is None
    earlier = act([], lay(BASE, []), 3, 3, move_start(-0.1, BASE[2]))
    assert earlier is not None
    assert lay(BASE, earlier).cues[3].start == 5.9


def test_an_action_on_edited_lines_takes_their_edits_whole_and_revert_brings_the_steps_lines_back() -> None:
    edits = act([], lay(BASE, []), 1, 2, merge)
    assert edits is not None
    edits = act(edits, lay(BASE, edits), 1, 1, edit_text("Both"))
    assert edits is not None
    assert (len(edits), texts(edits)) == (1, ["One.", "Both", "Four."])
    assert texts(revert(edits, 0)) == [c.text for c in BASE]


def test_a_deleted_line_between_others_stays_with_them_in_a_later_merge() -> None:
    edits = act([], lay(BASE, []), 1, 1, delete)
    assert edits is not None
    assert texts(edits) == ["One.", "[laughter]", "Four."]
    merged = act(edits, lay(BASE, edits), 0, 1, merge)
    assert merged is not None
    assert len(merged) == 1
    assert texts(merged) == ["One.\n[laughter]", "Four."]
    assert lay(BASE, merged).unmatched == ()
