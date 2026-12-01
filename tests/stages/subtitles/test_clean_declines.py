"""Declined cleanup changes: an input of the file's clean step, in its key only when there are any."""

from __future__ import annotations

from showrunner.core.cue import Cue
from showrunner.stages.subtitles.clean import keep_declined
from showrunner.stages.subtitles.edits import Decline
from showrunner.stages.subtitles.plan import Step, StepKind, declined_step, declines_of
from showrunner.tools.cleanit import CueResult

STEP = Step(StepKind.CLEAN, sets=("hi",), rules="abc")


def test_no_declines_leave_the_step_as_it_was_so_kept_results_stay_reused() -> None:
    assert declined_step(STEP, ()) == STEP
    held = declined_step(STEP, [Decline("drop", "[door]")])
    assert held != STEP
    assert declines_of(held) == {Decline("drop", "[door]")}
    assert declined_step(held, ()) == STEP


def test_a_declined_rule_keeps_its_line_and_other_changes_stay() -> None:
    door, name, other = Cue(1, 2, "[door]"), Cue(3, 4, "Hi, Sam."), Cue(5, 6, "[wind]")
    results = [CueResult(door, None, ("drop",)), CueResult(name, "Hi.", ("names",)), CueResult(other, None, ("drop",))]
    kept = keep_declined(results, frozenset({Decline("drop", "[door]"), Decline("names", "Hi, Sam.")}))
    assert [r.text for r in kept] == ["[door]", "Hi, Sam.", None]
    assert keep_declined(results, frozenset()) == results
