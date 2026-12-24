"""The line actions every view shares: they write the edit layer, undo across views, edits that no longer fit."""

from __future__ import annotations

from showrunner.app.batches.edits import EditLayer
from showrunner.app.jobs.results import ResultStore
from showrunner.app.review.actions import LineActions, needing_look, next_needing_look, save_new_file
from showrunner.core.cue import Cue, read_cues, write_cues
from showrunner.core.language import Language
from showrunner.stages.subtitles import FinishedSubtitle, Source, Step, StepKind, SubtitlePlan
from showrunner.stages.subtitles.edits import Anchor, Edit, MovedEdit
from showrunner.stages.subtitles.shifts import follow, lay_shifts, make_shift

BASE = [Cue(1.0, 2.0, "One."), Cue(2.1, 4.0, "Two words"), Cue(4.3, 6.0, "Three.")]


def texts(actions: LineActions) -> list[str]:
    return [c.text for c in actions.laid("a", BASE).cues]


def test_an_action_writes_the_layer_and_undo_and_redo_step_through_it() -> None:
    actions = LineActions(EditLayer())
    assert actions.edit("a", BASE, 0, "Uno.")
    assert actions.merge("a", BASE, 1)
    assert texts(actions) == ["Uno.", "Two words\nThree."]
    assert actions.undo("a")
    assert texts(actions) == ["Uno.", "Two words", "Three."]
    assert actions.undo("a")
    assert not actions.undo("a")
    assert actions.redo("a")
    assert texts(actions)[0] == "Uno."


def test_the_end_moves_against_the_laid_neighbour_and_the_first_line_has_none_before_it() -> None:
    actions = LineActions(EditLayer())
    assert actions.end("a", BASE, 1, later=True)
    assert actions.laid("a", BASE).cues[1].end == 4.1
    assert actions.end("a", BASE, 1, later=True)
    assert actions.laid("a", BASE).cues[1].end == 4.2
    assert actions.end("a", BASE, 1, later=True)
    assert actions.laid("a", BASE).cues[1].end == 4.22  # 4.3 less the gap
    assert not actions.end("a", BASE, 1, later=True)
    assert not actions.words_to_previous("a", BASE, 0, 2)
    assert actions.start("a", BASE, 0, later=False)
    assert actions.laid("a", BASE).cues[0].start == 0.9


def test_revert_takes_a_line_or_the_whole_file_back_to_the_steps() -> None:
    actions = LineActions(EditLayer())
    actions.edit("a", BASE, 0, "Uno.")
    actions.delete("a", BASE, 2)
    assert actions.revert_line("a", BASE, 0)
    assert not actions.revert_line("a", BASE, 0)
    assert texts(actions) == ["One.", "Two words"]
    assert actions.revert_file("a")
    assert texts(actions) == [c.text for c in BASE]


def test_an_edit_that_no_longer_fits_is_listed_then_placed_or_dropped() -> None:
    actions = LineActions(EditLayer())
    actions.edit("a", BASE, 1, "Two changed")
    rerun = [BASE[0], Cue(2.1, 4.0, "Two other words"), BASE[2]]
    (unfit,) = actions.unfit("a", rerun)
    assert (unfit.before, unfit.after) == ("Two words", "Two changed")
    assert actions.place_unfit("a", rerun, unfit.number, 1)
    assert [c.text for c in actions.laid("a", rerun).cues] == ["One.", "Two changed", "Three."]
    assert actions.unfit("a", rerun) == []
    actions.undo("a")
    assert actions.drop_unfit("a", 0)
    assert [c.text for c in actions.laid("a", rerun).cues] == [c.text for c in rerun]


def test_f8_finds_the_next_line_that_needs_a_look_and_wraps_round() -> None:
    cues = [Cue(0, 3, "ok"), Cue(3.1, 3.5, "short"), Cue(4, 8, "fine"), Cue(9, 9.2, "a")]
    assert needing_look(cues) == [1, 3]
    assert next_needing_look(cues, 1) == 3
    assert next_needing_look(cues, 3) == 1
    assert next_needing_look(cues, 2, forward=False) == 1
    assert next_needing_look(cues[:1], 0) is None


def test_save_as_new_file_writes_the_laid_subtitle_as_the_next_free_number(tmp_path) -> None:
    video = tmp_path / "Show - S01E01.mkv"
    video.write_bytes(b"")
    finished = FinishedSubtitle(Source.EMBEDDED, Language("tur"), (Step(StepKind.READ),), "srt")
    plan = SubtitlePlan(video, (finished,))
    results = ResultStore(tmp_path / "results")
    results.final(plan, finished).parent.mkdir(parents=True)
    write_cues(results.final(plan, finished), BASE)
    (tmp_path / "Show - S01E01 (2).tr.srt").write_text("taken", encoding="utf-8")
    actions = LineActions(EditLayer())
    actions.edit("a", BASE, 0, "Uno.")
    written = save_new_file(results, plan, finished, actions.layer.of("a").edits)
    assert written.name == "Show - S01E01 (3).tr.srt"
    assert [c.text for c in read_cues(written)] == ["Uno.", "Two words", "Three."]
    assert read_cues(results.final(plan, finished))[0].text == "One."


FAST = [Cue(1.0, 1.5, "Hi."), Cue(4.0, 4.4, "x" * 30), Cue(8.0, 9.0, "Fine.")]


def test_fix_timing_is_one_change_of_edits_that_one_undo_takes_back() -> None:
    actions = LineActions(EditLayer())
    assert actions.fixable(FAST) == (1, 2, 0)
    assert actions.fix_timing("a", FAST) == 2
    laid = actions.laid("a", FAST).cues
    assert [(c.start, c.end) for c in laid] == [(1.0, 2.0), (4.0, 5.2), (8.0, 9.0)]
    assert actions.fixable(laid) == (0, 0, 0)
    assert actions.fix_timing("a", FAST) == 0
    assert actions.undo("a")
    assert actions.laid("a", FAST).cues == FAST


def test_stretch_moves_one_lines_end_toward_the_reading_speed_by_the_places_values() -> None:
    from showrunner.stages.subtitles.timing import Timing

    actions = LineActions(EditLayer(), Timing(fastest=20.0, gap=0.5))
    assert not actions.stretch("a", FAST, 0)  # short, not too fast: Stretch follows the reading speed only
    assert actions.stretch("a", FAST, 1)
    assert actions.laid("a", FAST).cues[1].end == 5.5  # 30 characters at 20 a second
    assert actions.gap == 0.5


def test_keeping_the_end_of_a_fixed_line_is_an_edit_that_reverts_with_the_line() -> None:
    fixed_base = [Cue(1.0, 2.0, "Hi."), Cue(4.0, 5.2, "x" * 30), Cue(8.0, 9.0, "Fine.")]  # as the timing step made them
    actions = LineActions(EditLayer())
    assert actions.keep_end("a", fixed_base, 1, 4.4)
    assert actions.laid("a", fixed_base).cues[1].end == 4.4
    assert actions.revert_line("a", fixed_base, 1)
    assert actions.laid("a", fixed_base).cues[1].end == 5.2


def test_a_mark_holds_the_line_as_the_steps_made_it_and_send_back_takes_the_marks() -> None:
    actions = LineActions(EditLayer())
    assert actions.mark("a", BASE, 1)
    assert actions.edit("a", BASE, 0, "Uno.")
    assert actions.marked("a", BASE) == [1]
    # An edited line is sent only where it is marked; its mark names the line as the steps made it.
    assert actions.mark("a", BASE, 0)
    assert actions.marked("a", BASE) == [0, 1]
    assert actions.mark("a", BASE, 0, marked=False)
    assert actions.send_back("a", BASE) == (Anchor(2.1, 4.0, "Two words"),)
    assert actions.marked("a", BASE) == []
    assert actions.layer.of("a").rounds == ((Anchor(2.1, 4.0, "Two words"),),)
    # Sent back is not undone: the job already runs it.
    assert not actions.undo("a")
    # With nothing marked, every line no edit changed goes.
    assert actions.send_back("a", BASE) == (Anchor(2.1, 4.0, "Two words"), Anchor(4.3, 6.0, "Three."))


SYNCED = [Cue(10.0, 12.0, "One."), Cue(20.0, 22.0, "Two."), Cue(30.0, 32.0, "Three."), Cue(40.0, 42.0, "Four.")]
RESPLIT = [Cue(13.7, 15.7, "One."), Cue(23.7, 25.7, "Two."), Cue(33.7, 35.7, "Three."), Cue(40.0, 42.0, "Four.")]


def moved_before_a_re_split(actions: LineActions) -> None:
    """The first three lines shifted 3 s later, and re-split 0.7 s further than that."""
    held = actions.layer.of("a").edits
    shift = make_shift(SYNCED, {0, 1, 2}, 5.0, 35.0, 3.0, False)
    assert shift is not None
    moved = follow(held, SYNCED, lay_shifts(SYNCED, []), lay_shifts(SYNCED, [shift]), resplit=True)
    assert all(isinstance(edit, MovedEdit) for edit in moved)
    actions.layer.set_edits("a", moved)


def test_a_line_edited_before_its_shift_and_a_re_split_takes_every_further_action() -> None:
    actions = LineActions(EditLayer())
    actions.edit("a", SYNCED, 1, "Mine.")
    moved_before_a_re_split(actions)
    assert actions.edit("a", RESPLIT, 1, "Mine again.")
    assert actions.unfit("a", RESPLIT) == []
    (cue,) = [c for c in actions.laid("a", RESPLIT).cues if c.start == 23.7]
    assert (cue.end, cue.text) == (25.7, "Mine again.")
    assert actions.layer.of("a").edits == (Edit((Anchor.of(RESPLIT[1]),), (cue,)),)  # the first is not left behind
    # The time, a merge with the next line, and a mark act on it too; the text as the steps made it drops the edit.
    assert actions.end("a", RESPLIT, 1, later=True)
    assert actions.laid("a", RESPLIT).cues[1].end == 25.8
    assert actions.merge("a", RESPLIT, 1)
    assert (len(actions.laid("a", RESPLIT).lines), actions.unfit("a", RESPLIT)) == (3, [])
    actions.undo("a")
    actions.undo("a")
    assert actions.edit("a", RESPLIT, 1, "Two.")
    assert actions.layer.of("a").edits == ()


def test_an_edit_moved_before_a_re_split_joins_others_and_the_timing_fix_without_being_lost() -> None:
    actions = LineActions(EditLayer())
    actions.delete("a", SYNCED, 1)
    actions.edit("a", SYNCED, 0, "Uno, and many more words than two seconds are enough to read out loud.")
    moved_before_a_re_split(actions)
    assert actions.fix_timing("a", RESPLIT) == 1
    assert actions.unfit("a", RESPLIT) == []
    assert actions.laid("a", RESPLIT).cues[0].end > 15.7
    # The deleted line between the two merged goes into the new edit.
    assert actions.merge("a", RESPLIT, 0)
    assert actions.unfit("a", RESPLIT) == []
    (edit,) = actions.layer.of("a").edits
    assert edit.anchors == tuple(Anchor.of(cue) for cue in RESPLIT[:3])


def test_a_mark_and_a_tick_on_a_moved_edit_name_the_line_as_the_steps_made_it() -> None:
    actions = LineActions(EditLayer())
    actions.edit("a", SYNCED, 1, "Mine.")
    moved_before_a_re_split(actions)
    assert actions.mark("a", RESPLIT, 1)
    assert actions.layer.of("a").marks == {Anchor.of(RESPLIT[1])}
    assert actions.accept("a", RESPLIT, 1)
    assert actions.layer.accepted["a"] == {Anchor.of(RESPLIT[1])}
    assert (actions.marked("a", RESPLIT), actions.accepted("a", RESPLIT)) == ([1], [1])
    assert actions.revert_line("a", RESPLIT, 1)
    assert actions.marked("a", RESPLIT) == [1]


def test_a_second_edit_after_the_re_split_follows_the_shift_back() -> None:
    actions = LineActions(EditLayer())
    actions.edit("a", SYNCED, 1, "Mine.")
    moved_before_a_re_split(actions)
    actions.edit("a", RESPLIT, 1, "Mine again.")
    shift = make_shift(SYNCED, {0, 1, 2}, 5.0, 35.0, 3.0, False)
    assert shift is not None
    held = actions.layer.of("a").edits
    back = follow(held, SYNCED, lay_shifts(SYNCED, [shift]), lay_shifts(SYNCED, []), resplit=True)
    actions.layer.set_edits("a", back)
    assert [c.text for c in actions.laid("a", SYNCED).cues] == ["One.", "Mine again.", "Three.", "Four."]
