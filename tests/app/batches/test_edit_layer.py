"""The edit layer in the workspace file: kept with it, undone and redone per subtitle."""

from __future__ import annotations

import json

from showrunner.app.batches.batch import Batches
from showrunner.app.batches.edits import EditLayer, FileEdits
from showrunner.app.profiles.store import ProfileStore
from showrunner.core.cue import Cue
from showrunner.stages.subtitles.edits import Anchor, Decline, Edit, MovedEdit
from showrunner.stages.subtitles.shifts import Shift

EDIT = Edit((Anchor(1.0, 2.0, "One."),), (Cue(1.0, 2.2, "Uno."),))


def test_edits_and_declines_go_out_with_the_workspace_and_come_back(tmp_path) -> None:
    batches = Batches(ProfileStore(tmp_path))
    batches.edits.set_edits("a", [EDIT])
    batches.edits.decline("a", Decline("rule", "text"))
    batches.edits.set_edits("b", [Edit((Anchor(3.0, 4.0, "Two"),), ())])
    batches.edits.mark("b", [Anchor(5.0, 6.0, "Three")])
    # A layer that holds only marks or rounds sent back is kept too.
    batches.edits.send("c", (Anchor(1.0, 2.0, "Bir"),))
    moved = MovedEdit(EDIT.anchors, EDIT.lines, 1.2)
    batches.edits.set("d", FileEdits((moved,), shifts=(Shift(10.0, 70.0, -1.2, True, ((11.0, 15.5), (30.0,))),)))
    data = json.loads(json.dumps(batches.to_json()))
    again = Batches.from_json(ProfileStore(tmp_path), data)
    assert again.edits.files == batches.edits.files
    assert again.edits.of("c").rounds == ((Anchor(1.0, 2.0, "Bir"),),)


def test_an_entry_that_cannot_be_read_is_skipped_and_the_rest_kept() -> None:
    data = EditLayer().to_json()
    data = [{"subtitle": "a", "edits": [{"anchors": [[1, 2, "x"]], "lines": []}, {"anchors": "bad"}], "declines": [1]}]
    assert EditLayer.from_json(data).of("a") == FileEdits((Edit((Anchor(1.0, 2.0, "x"),), ()),))
    assert EditLayer.from_json("nonsense").files == {}


def test_undo_and_redo_step_through_every_change_of_one_subtitle_only() -> None:
    layer = EditLayer()
    layer.set_edits("a", [EDIT])
    layer.decline("a", Decline("rule", "text"))
    layer.set_edits("b", [EDIT])
    assert layer.undo("a")
    assert layer.of("a") == FileEdits((EDIT,))
    assert layer.of("b") == FileEdits((EDIT,))
    assert layer.undo("a")
    assert not layer.undo("a")
    assert "a" not in layer.files
    assert layer.redo("a")
    assert layer.redo("a")
    assert not layer.redo("a")
    assert layer.of("a").declines == {Decline("rule", "text")}
    layer.undo("a")
    layer.set_edits("a", [])
    assert not layer.can_redo("a")


def test_accepting_takes_a_decline_back_and_a_change_that_changes_nothing_is_not_kept() -> None:
    layer = EditLayer()
    assert not layer.set_edits("a", [])
    layer.decline("a", Decline("rule", "text"))
    assert layer.decline("a", Decline("rule", "text"), declined=False)
    assert "a" not in layer.files
    assert not layer.can_redo("a")


def test_a_file_written_before_shifts_reads_as_one_with_none_and_a_broken_shift_is_skipped() -> None:
    data = EditLayer().to_json()
    data = [{"subtitle": "a", "edits": [{"anchors": [[1, 2, "x"]], "lines": []}], "declines": []}]
    assert EditLayer.from_json(data).of("a").shifts == ()
    data[0]["shifts"] = [[1, 2], [1, 2, 0.5, False, [[1.0]]], "bad", [1, 2, 0.5, False, []]]
    assert EditLayer.from_json(data).of("a").shifts == (Shift(1.0, 2.0, 0.5, False, ((1.0,),)),)
