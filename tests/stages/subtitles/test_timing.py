"""The timing fixes: only ends of flagged lines move, within the room before the next line less the gap kept."""

from __future__ import annotations

import random
from pathlib import Path

from showrunner.core.cue import Cue, read_cues, write_cues
from showrunner.stages.subtitles.quality import check
from showrunner.stages.subtitles.timing import (
    Fix,
    Timing,
    fix,
    fixed,
    read_fixes,
    write_fixes,
)

EVERY = Timing().every()


def test_a_short_line_is_lengthened_to_the_shortest_on_screen() -> None:
    cues = [Cue(0.0, 0.5, "Hi."), Cue(5.0, 7.0, "Fine.")]
    assert fix(cues, EVERY) == [Fix(0, 0.0, "Hi.", 0.5, 1.0)]


def test_a_fast_line_is_stretched_to_the_reading_speed_rounded_up_to_the_millisecond() -> None:
    cues = [Cue(0.0, 1.0, "x" * 31)]  # 31 characters at 25 a second need 1.24 s
    assert fix(cues, EVERY) == [Fix(0, 0.0, "x" * 31, 1.0, 1.24)]
    cues = [Cue(0.0, 1.0, "x" * 29 + "yz")]
    after = fixed(cues, fix(cues, Timing(fastest=30.0)))
    assert after[0].end == 1.034  # 31 / 30 = 1.0333...: rounded up, never down into the limit
    assert check(after, (1.0, 30.0)).too_fast == ()


def test_the_end_stops_at_the_next_start_less_the_gap() -> None:
    cues = [Cue(0.0, 0.5, "Hi."), Cue(0.7, 2.0, "There.")]
    assert fix(cues, EVERY)[0].after == 0.62
    assert fix(cues, Timing(shortest=1.0, gap=0.0))[0].after == 0.7


def test_no_room_moves_nothing_and_starts_never_move() -> None:
    cues = [Cue(0.0, 0.5, "Hi."), Cue(0.55, 2.0, "There.")]
    assert fix(cues, EVERY) == []


def test_a_line_under_the_limits_keeps_its_end() -> None:
    cues = [Cue(0.0, 2.0, "Hello."), Cue(2.01, 4.0, "Bye.")]  # a narrow gap, but nothing flagged
    assert fix(cues, EVERY) == []


def test_an_empty_part_is_left_as_it_is() -> None:
    cues = [Cue(0.0, 0.5, "x" * 30), Cue(5.0, 7.0, "Fine.")]
    assert fix(cues, Timing()) == []
    assert fix(cues, Timing(shortest=1.0))[0].after == 1.0  # still too fast: not stretched
    assert fix(cues, Timing(fastest=25.0))[0].after == 1.2


def test_an_overlap_is_cut_back_unless_the_line_would_become_too_short() -> None:
    cues = [Cue(0.0, 3.0, "One."), Cue(2.0, 4.0, "Two."), Cue(2.9, 5.0, "Three.")]
    found = fix(cues, Timing(cut_back=True))
    assert [(f.index, f.after) for f in found] == [(0, 1.92)]  # the second would be 0.82 s: too short, left
    assert fix(cues, Timing())[:1] == []


def test_stretch_on_one_line_only() -> None:
    cues = [Cue(0.0, 0.5, "x" * 30), Cue(5.0, 5.5, "y" * 30)]
    assert [f.index for f in fix(cues, Timing(fastest=25.0), only=1)] == [1]


def test_after_a_fix_with_room_the_report_flags_nothing_also_after_writing(tmp_path: Path) -> None:
    rng = random.Random(7)
    cues, at = [], 0.0
    for _ in range(300):
        start = at + rng.uniform(1.7, 3.0)  # room for any line to reach its limits
        cues.append(Cue(round(start, 3), round(start + rng.uniform(0.2, 1.5), 3), "x" * rng.randint(1, 40)))
        at = start
    after = fixed(cues, fix(cues, EVERY))
    assert check(after).problems == 0
    path = tmp_path / "out.srt"
    write_cues(path, after)
    assert check(read_cues(path, None)).problems == 0
    assert [c.start for c in after] == [c.start for c in cues]


def test_the_values_are_read_from_the_row_and_set_parts_are_the_step_settings() -> None:
    timing = Timing.of({"shortest": "1.2", "fastest": "x", "gap": "0", "overlaps": "cut"})
    assert timing == Timing(1.2, None, 0.0, True)
    assert timing.limits == (1.2, 25.0)
    assert timing.settings() == (("gap", "0.0"), ("overlaps", "cut"), ("shortest", "1.2"))
    assert Timing().kept == 0.08
    assert not Timing(gap=0.1).fixes_something


def test_the_fixes_are_kept_beside_the_result(tmp_path: Path) -> None:
    result = tmp_path / "r.srt"
    assert read_fixes(result) == []
    write_fixes(result, [Fix(3, 1.0, "Hi", 1.5, 2.0)])
    assert read_fixes(result) == [Fix(3, 1.0, "Hi", 1.5, 2.0)]


def test_the_runner_writes_the_fixed_result_and_its_change_list(tmp_path: Path) -> None:
    from showrunner.stages.subtitles.plan import Step, StepKind
    from showrunner.stages.subtitles.timing import timing_runner
    from showrunner.stages.subtitles.work import StepWork

    source, output = tmp_path / "in.srt", tmp_path / "out.srt"
    write_cues(source, [Cue(0.0, 0.5, "Hi."), Cue(5.0, 7.0, "Fine.")])
    step = Step(StepKind.TIMING, settings=(("shortest", "1.0"),))
    timing_runner(StepWork(step, tmp_path / "v.mkv", source, None, None, None, output), None)
    assert [c.end for c in read_cues(output, None)] == [1.0, 7.0]
    assert read_fixes(output) == [Fix(0, 0.0, "Hi.", 0.5, 1.0)]
