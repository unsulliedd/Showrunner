"""The sync step: any engine's outcome judged by the same two thresholds and the speech, a subtitle in sync kept as it
is, the reference given without its sound descriptions, the lines said in a hole of the reference placed apart from
the engine, and what the step found kept beside its result."""

from __future__ import annotations

import itertools
import json
import random
import threading
from dataclasses import replace
from pathlib import Path
from typing import ClassVar

import pytest
from tests.stages.subtitles.test_anchors import embed

from showrunner.core.cue import Cue, read_cues, write_cues
from showrunner.core.language import Language
from showrunner.stages.subtitles import Step, StepKind, SyncEngine
from showrunner.stages.subtitles.anchors import read_anchors
from showrunner.stages.subtitles.plan import SHIFTS
from showrunner.stages.subtitles.shifts import make_shift
from showrunner.stages.subtitles.sync import (
    STRETCH,
    SyncFound,
    accept,
    anchors_path,
    hole_lines,
    holes,
    judge,
    place,
    read_report,
    settle,
    shift_runner,
    stretches,
    sync_runner,
    thresholds,
)
from showrunner.stages.subtitles.work import StepWork
from showrunner.tools.meaning import MeaningError
from showrunner.tools.process import ProcessCancelledError
from showrunner.tools.sync import IN_SYNC_BELOW, UNSURE_BELOW, Setting, SyncError, SyncOutcome, SyncRequest


class Engine:
    """Stands in for an engine: moves every line by `offset` and answers what it was told to."""

    name: ClassVar[str] = "ffsubsync"
    settings: ClassVar[tuple[Setting, ...]] = ()
    defaults: ClassVar[dict[str, str]] = {IN_SYNC_BELOW: "0.3", UNSURE_BELOW: "0.1"}

    def __init__(self, outcome: SyncOutcome, audio: bool = True) -> None:
        self.outcome, self.audio = outcome, audio
        self.requests: list[SyncRequest] = []
        self.references: list[list[Cue]] = []  # the reference each request was given, read while it lies there
        self.subtitles: list[list[Cue]] = []  # the subtitle each request was given, likewise

    def sync(self, request: SyncRequest) -> SyncOutcome:
        self.requests.append(request)
        if request.reference is not None:
            self.references.append(read_cues(request.reference))
        cues = read_cues(request.subtitle)
        self.subtitles.append(cues)
        write_cues(request.output, moved(cues, self.outcome.offset))
        if request.progress is not None:
            request.progress(1.0)
        return self.outcome


def outcome(offset: float = 2.0, score: float = 0.5, **given: object) -> SyncOutcome:
    return SyncOutcome(offset, score=score, length=100.0, **given)  # type: ignore[arg-type]


def work(tmp_path: Path, reference: Path | None = None, settings: tuple[tuple[str, str], ...] = ()) -> StepWork:
    source = tmp_path / "in.srt"
    write_cues(source, [Cue(10.0, 12.0, "hello")])
    step = Step(StepKind.SYNC, engine=SyncEngine.FFSUBSYNC, settings=settings)
    return StepWork(step, tmp_path / "v.mkv", source, reference, Language("tur"), None, tmp_path / "result" / "out.srt")


def found(given: SyncOutcome, defaults: dict[str, str] | None = None, **read: object) -> SyncFound:
    """What an engine found, as the step keeps it."""
    defaults = Engine.defaults if defaults is None else defaults
    o = given
    return SyncFound("ffsubsync", o.offset, o.scale, o.score, o.unsure, o.length, defaults, **read)  # type: ignore[arg-type]


def run(engine: Engine, given: StepWork, cancel: threading.Event | None = None) -> None:
    given.output.parent.mkdir(parents=True, exist_ok=True)
    sync_runner({"ffsubsync": engine})(given, cancel)


def test_a_subtitle_off_by_more_than_the_threshold_is_moved(tmp_path: Path) -> None:
    given = work(tmp_path)
    run(Engine(outcome(2.0)), given)
    assert [cue.start for cue in read_cues(given.output)] == [12.0]
    report = read_report(given.output)
    assert report is not None
    assert (report.offset, report.in_sync, report.needs_review) == (2.0, False, False)


def test_a_subtitle_already_in_sync_is_kept_byte_for_byte(tmp_path: Path) -> None:
    given = work(tmp_path)
    assert given.source is not None
    given.source.write_bytes("1\n00:00:10,000 --> 00:00:12,000\nmerhaba ş\n".encode("cp1254"))
    run(Engine(outcome(0.1)), given)
    assert given.output.read_bytes() == given.source.read_bytes()
    # The bytes are the original's, so a reader that is told the language reads them as it reads the original.
    assert read_cues(given.output, Language("tur")) == read_cues(given.source, Language("tur"))
    assert "ş" in read_cues(given.output, Language("tur"))[0].text
    report = read_report(given.output)
    assert report is not None
    assert report.in_sync
    assert report.shift == pytest.approx(0.1)


def test_a_stretch_counts_towards_being_in_sync(tmp_path: Path) -> None:
    # No offset, but a frame rate change moves the last line of a 100 s subtitle by 0.1 s, and of a 1000 s one by 1 s.
    assert judge(found(SyncOutcome(0.0, scale=1.001, length=100.0)), {}).in_sync
    assert not judge(found(SyncOutcome(0.0, scale=1.001, length=1000.0)), {}).in_sync


def test_a_low_score_or_the_engines_doubt_needs_review(tmp_path: Path) -> None:
    assert not judge(found(outcome(score=0.1)), {}).needs_review
    assert judge(found(outcome(score=0.09)), {}).needs_review
    assert judge(found(outcome(score=0.9, unsure=True)), {}).needs_review


def test_the_places_thresholds_replace_the_engines_defaults(tmp_path: Path) -> None:
    settings = {IN_SYNC_BELOW: "3", UNSURE_BELOW: "0.7"}
    assert thresholds(Engine.defaults, settings) == (3.0, 0.7)
    report = judge(found(outcome(2.0, 0.6)), settings)
    assert (report.in_sync, report.needs_review) == (True, True)
    # A value that is no number, or below zero, is the default.
    assert thresholds(Engine.defaults, {IN_SYNC_BELOW: "soon", UNSURE_BELOW: "-1"}) == (0.3, 0.1)


def test_the_step_gives_the_engine_what_it_needs(tmp_path: Path) -> None:
    reference = tmp_path / "reference.srt"
    write_cues(reference, [Cue(10.0, 12.0, "Hello.")])
    given = work(tmp_path, reference, (("max_offset", "20"), (IN_SYNC_BELOW, "0.5")))
    engine = Engine(outcome())
    seen: list[float] = []
    run(engine, replace(given, progress=seen.append))
    (request,) = engine.requests
    # The engine writes its own result beside the step's, and gets none of the settings that only judge it.
    assert (request.subtitle, request.reference) == (given.source, reference)
    assert request.output.parent == given.output.parent
    assert request.output != given.output
    assert dict(request.settings) == {"max_offset": "20"}
    assert request.language == Language("tur")
    assert seen == [1.0]


def test_the_audio_needs_an_engine_that_can_listen(tmp_path: Path) -> None:
    with pytest.raises(SyncError, match="audio"):
        run(Engine(outcome(), audio=False), work(tmp_path))


def test_an_engine_that_is_not_there_is_refused(tmp_path: Path) -> None:
    given = work(tmp_path)
    given = replace(given, step=replace(given.step, engine=SyncEngine.ALASS))
    with pytest.raises(SyncError, match="alass"):
        run(Engine(outcome()), given)


def test_a_step_that_has_not_run_has_no_report(tmp_path: Path) -> None:
    assert read_report(tmp_path / "nothing.srt") is None
    (tmp_path / "bad.srt.sync.json").write_text("{", encoding="utf-8")
    assert read_report(tmp_path / "bad.srt") is None


def test_an_engine_with_no_score_has_no_score_threshold() -> None:
    defaults = {IN_SYNC_BELOW: "0.3"}
    # A value kept on a place from before is not used.
    assert thresholds(defaults, {UNSURE_BELOW: "0.9"}) == (0.3, 0.0)
    assert not judge(found(outcome(score=0.5), defaults), {UNSURE_BELOW: "0.9"}).needs_review


REFERENCE = [Cue(1.0, 2.0, "I hate them."), Cue(2.1, 3.0, "[laughter]"), Cue(3.1, 4.0, "♪")]


def test_the_engine_gets_the_reference_without_its_sound_descriptions(tmp_path: Path) -> None:
    reference = tmp_path / "reference.srt"
    write_cues(reference, REFERENCE)
    engine = Engine(outcome())
    run(engine, work(tmp_path, reference))
    assert [cue.text for cue in engine.references[0]] == ["I hate them."]
    assert engine.requests[0].reference != reference
    assert read_cues(reference) == REFERENCE


def test_kept_sound_descriptions_reach_the_engine_and_not_its_settings(tmp_path: Path) -> None:
    reference = tmp_path / "reference.srt"
    write_cues(reference, REFERENCE)
    engine = Engine(outcome())
    run(engine, work(tmp_path, reference, (("off_speech_beyond", "2"), ("sounds", "keep"))))
    (request,) = engine.requests
    assert request.reference == reference
    assert dict(request.settings) == {}


def speech_map(*spans: tuple[float, float], length: float) -> bytes:
    marks = bytearray(round(length * 100))
    for start, end in spans:
        marks[round(start * 100) : round(end * 100)] = b"" * (round(end * 100) - round(start * 100))
    return bytes(marks)


def lines(length: float) -> list[Cue]:
    """Lines said where they are shown, at uneven gaps as speech comes, so no shift but the right one fits them."""
    found, at = [], 1.0
    for gap, said in itertools.cycle(((1.3, 2.1), (3.7, 1.2), (0.6, 2.9), (2.2, 1.6), (4.9, 2.4))):
        if at + said > length - 5:
            return found
        found.append(Cue(at, at + said, "line"))
        at += said + gap
    return found


# Four stretches of lines, each said where it is shown.
LINES = lines(480.0)
SPEECH = speech_map(*((cue.start, cue.end) for cue in LINES), length=480.0)


def moved(cues: list[Cue], by: float, after: float = 0.0) -> list[Cue]:
    return [replace(c, start=c.start + by, end=c.end + by) if c.start >= after else c for c in cues]


def test_every_stretch_is_read_with_the_shift_back() -> None:
    assert stretches(LINES, SPEECH) == (
        (0.0, 120.0, 0.0),
        (120.0, 240.0, 0.0),
        (240.0, 360.0, 0.0),
        (360.0, 480.0, 0.0),
    )
    # The second half 2 s late: its two stretches read 2 s back.
    late = moved(LINES, 2.0, after=STRETCH * 2)
    assert stretches(late, SPEECH)[2:] == ((240.0, 360.0, -2.0), (360.0, 480.0, -2.0))
    assert {shift for _, _, shift in stretches(moved(LINES, 0.8), SPEECH)} == {-0.8}
    # Stretches given as spans are read as given, so one need not cross a cut.
    assert stretches(late, SPEECH, spans=((0.0, 239.0), (241.0, 480.0))) == ((0.0, 239.0, 0.0), (241.0, 480.0, -2.0))
    # Too little subtitle in a stretch to tell: it is passed over.
    assert stretches([Cue(10.0, 12.0, "one")], SPEECH) == ()


def test_a_result_off_the_speech_in_two_stretches_beyond_the_threshold_needs_review() -> None:
    assert not judge(found(outcome(), moved=((0.0, 120.0, 2.0), (120.0, 240.0, 0.5))), {}).needs_review
    off = ((0.0, 120.0, 2.0), (120.0, 240.0, 1.5))
    report = judge(found(outcome(), moved=off), {})
    assert (report.needs_review, report.off_speech) == (True, off)
    assert not judge(found(outcome(), moved=off), {"off_speech_beyond": "1.6"}).needs_review
    # A subtitle in sync is kept as it was, so it is checked as it was.
    report = judge(found(outcome(0.1), moved=off, kept=((0.0, 120.0, 0.0), (120.0, 240.0, 0.0))), {})
    assert (report.in_sync, report.needs_review) == (True, False)


def test_the_step_checks_its_result_on_the_speech_map(tmp_path: Path) -> None:
    given = work(tmp_path)
    assert given.source is not None
    # The engine finds it in sync, so it is kept as it is, 2 s late: that is checked too.
    write_cues(given.source, moved(LINES, 2.0))
    speech = tmp_path / "speech.map"
    speech.write_bytes(SPEECH)
    run(Engine(outcome(0.0)), replace(given, speech=speech))
    report = read_report(given.output)
    assert report is not None
    assert report.needs_review
    assert [shift for _, _, shift in report.off_speech] == [-2.0] * 4
    # Without a map, nothing is checked.
    run(Engine(outcome(0.0)), given)
    report = read_report(given.output)
    assert report is not None
    assert (report.needs_review, report.off_speech) == (False, ())


def test_a_changed_threshold_judges_the_kept_result_again_and_settles_the_file(tmp_path: Path) -> None:
    given = work(tmp_path)
    assert given.source is not None
    run(Engine(outcome(0.4)), given)
    assert [cue.start for cue in read_cues(given.output)] == [10.4]
    loose = {IN_SYNC_BELOW: "0.5"}
    report = read_report(given.output, loose)
    assert report is not None
    assert report.in_sync
    settle(given.output, given.source, loose)
    assert given.output.read_bytes() == given.source.read_bytes()
    # Back to the default: the engine's result again; settled twice, the file is not written again.
    settle(given.output, given.source, {})
    assert [cue.start for cue in read_cues(given.output)] == [10.4]
    stamp = given.output.stat().st_mtime_ns
    settle(given.output, given.source, {})
    assert given.output.stat().st_mtime_ns == stamp


def test_an_accept_is_kept_with_the_result_until_the_engine_runs_again(tmp_path: Path) -> None:
    given = work(tmp_path)
    assert not accept(given.output)
    run(Engine(outcome(score=0.05)), given)
    report = read_report(given.output)
    assert report is not None
    assert report.needs_look
    assert accept(given.output)
    report = read_report(given.output, {UNSURE_BELOW: "0.2"})
    assert report is not None
    assert (report.needs_review, report.accepted, report.needs_look) == (True, True, False)
    run(Engine(outcome(score=0.05)), given)
    report = read_report(given.output)
    assert report is not None
    assert report.needs_look


def unrepeated(length: float) -> list[Cue]:
    """Lines at gaps that do not repeat, as speech comes, so a search over a minute finds one shift that fits them."""
    choose = random.Random(3)
    found, at = [], 1.0
    while (said := choose.uniform(0.8, 3.0)) + at < length - 5:
        found.append(Cue(round(at, 2), round(at + said, 2), "line"))
        at += said + choose.uniform(0.4, 5.0)
    return found


# A hole: the lines said from 190 s to 230 s have no reference cue, though the speech map has their speech.
HOLE = (190.0, 230.0)
SPOKEN = unrepeated(480.0)
HEARD = speech_map(*((cue.start, cue.end) for cue in SPOKEN), length=480.0)
IN_HOLE = [number for number, cue in enumerate(SPOKEN) if HOLE[0] <= cue.start and cue.end <= HOLE[1]]
SAID = [cue for number, cue in enumerate(SPOKEN) if number not in IN_HOLE]


def test_a_hole_is_speech_the_reference_says_nothing_over() -> None:
    (found,) = holes(SAID, HEARD)
    assert found == pytest.approx((SPOKEN[IN_HOLE[0]].start, SPOKEN[IN_HOLE[-1]].end))
    # A sound description says no words, so it does not close the hole.
    sound = Cue(found[0], found[1], "[speaking a foreign language]")
    assert holes([*SAID, sound], HEARD) == (found,)
    # Too little speech: no hole.
    short = [cue for number, cue in enumerate(SPOKEN) if number != IN_HOLE[0]]
    assert holes(short, HEARD) == ()
    assert holes(SPOKEN, HEARD) == ()


def test_the_lines_in_a_hole_are_found_on_a_subtitle_off_by_seconds() -> None:
    found = holes(SAID, HEARD)
    for by in (0.0, 3.0, -12.0, 25.0):
        assert hole_lines(moved(SPOKEN, by), HEARD, found) == frozenset(IN_HOLE)
    # Off by more after the hole than before it, as a subtitle timed to another cut is.
    assert hole_lines(moved(moved(SPOKEN, -1.0), 5.0, after=STRETCH * 2), HEARD, found) == frozenset(IN_HOLE)
    assert hole_lines(SPOKEN, HEARD, ()) == frozenset()


@pytest.mark.parametrize(
    ("reference", "offset", "review"),
    [
        (SPOKEN[20:21], 30.0, True),  # one line: the rest of the file is a hole, so no stretch is read
        (SPOKEN[20:21], 0.1, False),  # nothing moved
        (SPOKEN, -2.0, False),  # moved, and read on the speech
    ],
)
def test_a_move_the_speech_check_read_nothing_of_needs_review(
    tmp_path: Path, reference: list[Cue], offset: float, review: bool
) -> None:
    given = work(tmp_path, tmp_path / "reference.srt")
    assert given.source is not None
    assert given.reference is not None
    write_cues(given.reference, reference)
    write_cues(given.source, moved(SPOKEN, 2.0))
    speech = tmp_path / "speech.map"
    speech.write_bytes(HEARD)
    run(Engine(outcome(offset)), replace(given, speech=speech))
    report = read_report(given.output)
    assert report is not None
    assert (report.needs_review, report.off_speech) == (review, ())


def test_a_line_in_a_hole_takes_the_shift_of_its_neighbours_and_lies_on_the_holes_speech() -> None:
    speech = speech_map((20.0, 22.0), (23.0, 24.0), length=40.0)
    cues = [Cue(5.0, 6.0, "a"), Cue(16.0, 17.0, "early"), Cue(19.5, 26.0, "long"), Cue(20.4, 21.4, "in")]
    cues += [Cue(30.0, 31.0, "b")]
    others = [Cue(6.0, 7.0, "a"), Cue(33.0, 34.0, "b")]  # the engine moved them by 1 s and by 3 s
    placed = place(cues, others, {1, 2, 3}, speech, ((20.0, 24.0),))
    assert [placed[0], placed[4]] == others
    # Each is moved by the shift between its neighbours', then into the hole, its start onto speech and after the line
    # before it there: a line that would start before the hole starts at it, one that would end after it ends with it,
    # and one with no time left in it keeps its length.
    assert placed[1:4] == [Cue(20.0, 21.0, "early"), Cue(21.0, 24.0, "long"), Cue(24.0, 25.0, "in")]
    # Moved by 2.24 s into the silence at 22.64 s, a line starts with the speech after it.
    assert place([cues[0], cues[3], cues[4]], others, {1}, speech, ((20.0, 24.0),))[1] == Cue(23.0, 24.0, "in")
    # Two lines that would start together follow each other.
    together = place(
        [Cue(5.0, 6.0, "a"), Cue(15.0, 16.0, "one"), Cue(15.5, 16.5, "two")],
        others[:1],
        {1, 2},
        speech,
        ((20.0, 24.0),),
    )
    assert [(cue.start, cue.end) for cue in together[1:]] == [(20.0, 21.0), (21.0, 22.0)]


def test_the_engine_does_not_see_the_lines_in_a_hole_and_the_step_places_them(tmp_path: Path) -> None:
    given = work(tmp_path, tmp_path / "reference.srt")
    assert given.source is not None
    assert given.reference is not None
    write_cues(given.reference, SAID)
    write_cues(given.source, moved(SPOKEN, 2.0))
    speech = tmp_path / "speech.map"
    speech.write_bytes(HEARD)
    engine = Engine(outcome(-2.0))
    run(engine, replace(given, speech=speech))
    assert len(engine.subtitles[0]) == len(SPOKEN) - len(IN_HOLE)
    result = read_cues(given.output)
    assert [cue.text for cue in result] == [cue.text for cue in SPOKEN]
    assert [round(cue.start, 2) for cue in result] == [round(cue.start, 2) for cue in SPOKEN]
    report = read_report(given.output)
    assert report is not None
    # The stretch that holds the hole is not read on the speech.
    assert (report.placed, report.unchecked, report.needs_review) == (len(IN_HOLE), ((STRETCH, 2 * STRETCH),), False)
    # Kept as it was, nothing is placed.
    assert read_report(given.output, {IN_SYNC_BELOW: "5"}).placed == 0  # type: ignore[union-attr]
    # Without a map, the engine gets the subtitle whole.
    run(engine, given)
    assert engine.requests[-1].subtitle == given.source


def test_the_lines_in_a_hole_are_laid_on_its_burned_in_captions_and_shown_at_the_top(tmp_path: Path) -> None:
    given = work(tmp_path, tmp_path / "reference.srt")
    assert given.source is not None
    assert given.reference is not None
    write_cues(given.reference, SAID)
    write_cues(given.source, moved(SPOKEN, 2.0))
    speech = tmp_path / "speech.map"
    speech.write_bytes(HEARD)
    # Each line said in the hole has a caption shown 0.8 s after its voice starts: too late to go back to the voice.
    captions = tmp_path / "captions.srt"
    shown = [replace(SPOKEN[number], start=SPOKEN[number].start + 0.8, text=f"line {number}") for number in IN_HOLE]
    write_cues(captions, shown)
    run(Engine(outcome(-2.0)), replace(given, speech=speech, captions=captions))
    result = read_cues(given.output)
    assert [round(result[number].start, 2) for number in IN_HOLE] == [
        round(SPOKEN[number].start + 0.8, 2) for number in IN_HOLE
    ]
    assert all(result[number].text == "{\\an8}line" for number in IN_HOLE)
    assert all(not cue.text.startswith("{") for number, cue in enumerate(result) if number not in IN_HOLE)
    report = read_report(given.output)
    assert report is not None
    assert (report.placed, report.captioned) == (len(IN_HOLE), len(IN_HOLE))
    # No captions file, or one with none read: the lines are placed by the speech as before.
    write_cues(captions, [])
    run(Engine(outcome(-2.0)), replace(given, speech=speech, captions=captions))
    assert [round(cue.start, 2) for cue in read_cues(given.output)] == [round(cue.start, 2) for cue in SPOKEN]
    assert read_report(given.output).captioned == 0  # type: ignore[union-attr]


class Joining(Engine):
    """An engine that writes one line less than it was given."""

    def sync(self, request: SyncRequest) -> SyncOutcome:
        found = super().sync(request)
        write_cues(request.output, read_cues(request.output)[1:])
        return found


def test_an_engine_that_joins_lines_syncs_the_subtitle_whole(tmp_path: Path) -> None:
    given = work(tmp_path, tmp_path / "reference.srt")
    assert given.source is not None
    assert given.reference is not None
    write_cues(given.reference, SAID)
    write_cues(given.source, SPOKEN)
    speech = tmp_path / "speech.map"
    speech.write_bytes(HEARD)
    engine = Joining(outcome(0.0))
    run(engine, replace(given, speech=speech))
    assert engine.requests[-1].subtitle == given.source
    report = read_report(given.output)
    assert report is not None
    assert report.placed == 0


class Meaning:
    """Stands in for the meaning model: a text means the words `wN` it holds."""

    def vectors(self, texts, cancel=None, progress=None):  # type: ignore[no-untyped-def]
        if cancel is not None and cancel.is_set():
            raise ProcessCancelledError("cancelled", ["meaning"])
        return embed(texts)


def drifted(tmp_path: Path, rate: float = 23.976 / 25) -> StepWork:
    """A subtitle timed for 25 frames a second against a reference of 23.976, the same words in both."""
    starts = [30.0 + 4.0 * k for k in range(200)]
    reference = tmp_path / "reference.srt"
    write_cues(reference, [Cue(t, t + 1.5, f"w{k}") for k, t in enumerate(starts)])
    given = work(tmp_path, reference)
    write_cues(given.source, [Cue(t * rate, t * rate + 1.5, f"w{k}") for k, t in enumerate(starts)])
    return replace(given, reference_language=Language("eng"))


def run_with(engine: Engine, given: StepWork, meaning: object, cancel: threading.Event | None = None) -> None:
    given.output.parent.mkdir(parents=True, exist_ok=True)
    sync_runner({"ffsubsync": engine}, meaning, "digest")(given, cancel)  # type: ignore[arg-type]


def test_a_frame_rate_change_the_meaning_pairs_show_is_made_before_the_engine(tmp_path: Path) -> None:
    given = drifted(tmp_path)
    engine = Engine(outcome(0.5))
    run_with(engine, given, lambda: Meaning())
    (request,) = engine.requests
    assert request.stretched
    assert engine.subtitles[0][100].start == pytest.approx(30.0 + 400.0, abs=0.01)
    report = read_report(given.output)
    assert report is not None
    assert (report.meaning, report.stretch, report.scale) == ("made", pytest.approx(25 / 23.976), report.stretch)
    found = read_anchors(anchors_path(given.output))
    assert found is not None
    assert found.trusted
    assert found.model == "digest"


def test_without_a_change_the_engine_gets_the_subtitle_as_it_is(tmp_path: Path) -> None:
    given = drifted(tmp_path, 1.0)
    engine = Engine(outcome(0.5))
    run_with(engine, given, lambda: Meaning())
    (request,) = engine.requests
    assert (request.subtitle, request.stretched) == (given.source, False)


def test_a_language_the_model_does_not_cover_is_said_and_not_paired(tmp_path: Path) -> None:
    given = replace(drifted(tmp_path), language=Language("haw"))
    engine = Engine(outcome(0.5))
    run_with(engine, given, lambda: pytest.fail("opened"))
    report = read_report(given.output)
    assert report is not None
    assert report.meaning == "uncovered:haw"
    assert not anchors_path(given.output).exists()


def test_a_model_that_does_not_open_leaves_the_sync_as_it_was_and_says_why(tmp_path: Path) -> None:
    def broken() -> object:
        raise MeaningError("out of memory")

    given = drifted(tmp_path)
    engine = Engine(outcome(0.5))
    run_with(engine, given, broken)
    assert not engine.requests[0].stretched
    report = read_report(given.output)
    assert report is not None
    assert report.meaning == "failed:out of memory"


def test_cancel_stops_the_pairing(tmp_path: Path) -> None:
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(ProcessCancelledError):
        run_with(Engine(outcome(0.5)), drifted(tmp_path), lambda: Meaning(), cancel)


def test_no_meaning_model_or_the_audio_as_reference_is_no_pairing(tmp_path: Path) -> None:
    given = drifted(tmp_path)
    run(Engine(outcome(0.5)), given)
    report = read_report(given.output)
    assert report is not None
    assert report.meaning == ""
    (tmp_path / "audio").mkdir()
    audio = work(tmp_path / "audio")
    write_cues(audio.source, [Cue(10.0, 12.0, "w1")])
    run_with(Engine(outcome(0.5)), audio, lambda: pytest.fail("opened"))


class Alass(Engine):
    name: ClassVar[str] = "alass"


def cut(tmp_path: Path, step: Step | None = None) -> StepWork:
    """A subtitle made for another cut of the video: its first half 2 s early against the reference, its second half
    3 s late, the same words in both, at uneven gaps so no shift of a whole gap fits the speech."""
    starts = [30.0 + 4.0 * k + 0.6 * ((k * 7) % 5) for k in range(200)]
    reference = tmp_path / "reference.srt"
    write_cues(reference, [Cue(t, t + 1.5, f"w{k}") for k, t in enumerate(starts)])
    given = work(tmp_path, reference)
    levels = [2.0 if k < 100 else -3.0 for k in range(200)]
    write_cues(
        given.source, [Cue(t - d, t - d + 1.5, f"w{k}") for k, (t, d) in enumerate(zip(starts, levels, strict=True))]
    )
    return replace(given, reference_language=Language("eng"), step=step or given.step)


def test_a_subtitle_of_another_cut_is_moved_part_by_part(tmp_path: Path) -> None:
    given = cut(tmp_path)
    engine = Engine(outcome(0.5, scale=1.0))
    run_with(engine, given, lambda: Meaning())
    assert len(engine.requests) == 1  # the engine still runs
    result = read_cues(given.output)
    assert [cue.start for cue in result] == pytest.approx([30.0 + 4.0 * k + 0.6 * ((k * 7) % 5) for k in range(200)])
    report = read_report(given.output)
    assert report is not None
    assert [round(level, 2) for _, _, level in report.parts] == [2.0, -3.0]
    assert report.parts[1][0] == pytest.approx(430.0)
    assert (report.offset, report.shift, report.in_sync, report.needs_review) == (0.5, 3.0, False, False)


def test_an_engine_set_to_one_shift_keeps_its_result_and_says_so(tmp_path: Path) -> None:
    step = Step(StepKind.SYNC, engine=SyncEngine.ALASS, settings=(("splits", "off"),))
    given = cut(tmp_path, step)
    engine = Alass(outcome(0.5, scale=1.0))
    given.output.parent.mkdir(parents=True, exist_ok=True)
    sync_runner({"alass": engine}, lambda: Meaning(), "digest")(given, None)  # type: ignore[arg-type,dict-item]
    report = read_report(given.output)
    assert report is not None
    assert (report.parts, report.one_shift, report.offset) == ((), True, 0.5)
    assert read_cues(given.output)[0].start == pytest.approx(28.5)


def test_a_subtitle_of_one_level_keeps_the_engines_result(tmp_path: Path) -> None:
    given = drifted(tmp_path, 1.0)
    run_with(Engine(outcome(0.5, scale=1.0)), given, lambda: Meaning())
    report = read_report(given.output)
    assert report is not None
    assert (report.parts, report.one_shift) == ((), False)


def test_a_line_in_a_hole_is_found_at_its_pieces_level() -> None:
    from showrunner.stages.subtitles.anchors import Anchors, Piece
    from showrunner.stages.subtitles.sync import hole_lines_at

    given = [Cue(10.0, 11.0, "a"), Cue(20.0, 21.0, "b"), Cue(30.0, 31.0, "c")]
    found = Anchors(3, 3, 3, (), (), None, (Piece(0, 0, 0.0), Piece(1, 2, 25.0)), True, "digest", 1.0)
    # Line 1 lies at 45 s once moved by its piece, inside the hole; line 2 at 55 s, past it.
    assert hole_lines_at(given, found, ((40.0, 50.0),)) == frozenset({1})


def test_a_result_in_parts_is_judged_by_its_parts_and_not_the_engines_score() -> None:
    from showrunner.stages.subtitles.sync import windows

    parts = ((0.0, 90.0, 1.0), (90.0, 400.0, -2.0))
    assert windows(parts) == ((0.0, 90.0), (90.0, 193.33), (193.33, 296.67), (296.67, 400.0))
    base = found(outcome(score=0.0), parts=parts, largest=2.0)
    # The engine's doubt judges the engine's result, which this is not.
    assert not judge(base, {}).needs_review
    # One window off in a long part is common in a right result; a whole part of a minute or more is not.
    assert not judge(replace(base, moved=((90.0, 193.33, 2.0),)), {}).needs_review
    assert judge(replace(base, moved=((0.0, 90.0, 2.0),)), {}).needs_review
    short = replace(base, parts=((0.0, 40.0, 1.0), (40.0, 400.0, -2.0)), moved=((0.0, 40.0, 2.0),))
    assert not judge(short, {}).needs_review
    assert judge(replace(base, unplaced=3), {}).needs_review
    # The largest move of a line decides whether it was in sync already.
    assert judge(replace(base, largest=0.1), {}).in_sync


def test_a_report_of_the_shape_before_parts_reads_as_none(tmp_path: Path) -> None:
    output = tmp_path / "out.srt"
    (tmp_path / "out.srt.sync.json").write_text(
        '{"engine": "alass", "offset": 1.0, "scale": 1.0, "score": 1.0, "unsure": false, "length": 10.0, '
        '"defaults": {}, "moved": [[0.0, 0.5]], "kept": [], "unchecked": [120.0]}',
        encoding="utf-8",
    )
    assert read_report(output) is None


def test_parts_that_lie_further_off_the_speech_than_the_engines_result_are_not_taken(tmp_path: Path) -> None:
    given = cut(tmp_path)
    source = read_cues(given.source)
    # Speech where the engine puts the lines (the subtitle moved 0.5 s), so its result lies on it and the parts do not.
    speech = tmp_path / "speech.map"
    speech.write_bytes(speech_map(*((cue.start + 0.5, cue.end + 0.5) for cue in source), length=900.0))
    run_with(Engine(outcome(0.5, scale=1.0)), replace(given, speech=speech), lambda: Meaning())
    report = read_report(given.output)
    assert report is not None
    assert report.parts == ()
    assert read_cues(given.output)[0].start == pytest.approx(source[0].start + 0.5)
    # Speech where the reference says the lines: the parts lie on it and are taken.
    reference = read_cues(given.reference)  # type: ignore[arg-type]
    speech.write_bytes(speech_map(*((cue.start, cue.end) for cue in reference), length=900.0))
    run_with(Engine(outcome(0.5, scale=1.0)), replace(given, speech=speech), lambda: Meaning())
    report = read_report(given.output)
    assert report is not None
    assert len(report.parts) == 2


def test_a_line_laid_by_a_guess_in_silence_ends_on_the_voice_next_to_it(tmp_path: Path) -> None:
    given = cut(tmp_path)
    # Line 99, the last of the first part, has no partner: the reference lacks its cue and the voice under it. It is
    # 0.5 s long at 427.3 s, so either part leaves it in silence between the cues of lines 98 and 100: at 429.3 s by
    # the earlier part, where it stays with nothing to tell by, and at 424.3 s by the later one. Voice no line says
    # lies at 425-426 s.
    source = read_cues(given.source)
    source[99] = Cue(427.3, 427.8, "w99")
    write_cues(given.source, source)
    reference = [cue for cue in read_cues(given.reference) if cue.text != "w99"]  # type: ignore[arg-type]
    write_cues(given.reference, reference)  # type: ignore[arg-type]
    run_with(Engine(outcome(0.5, scale=1.0)), given, lambda: Meaning())
    assert read_cues(given.output)[99].start == pytest.approx(429.3)
    speech = tmp_path / "speech.map"
    speech.write_bytes(speech_map(*((cue.start, cue.end) for cue in reference), (425.0, 426.0), length=900.0))
    run_with(Engine(outcome(0.5, scale=1.0)), replace(given, speech=speech), lambda: Meaning())
    report = read_report(given.output)
    assert report is not None
    assert len(report.parts) == 2
    result = read_cues(given.output)
    # The voice after it (line 100's, at 430 s) lies past the later place by more than the margin; the voice before it
    # takes its end.
    assert (result[99].start, result[99].end) == pytest.approx((425.5, 426.0))
    assert result[100].start == pytest.approx(430.0)


def test_the_engines_result_is_judged_by_the_meaning_pairs_piece_by_piece(tmp_path: Path) -> None:
    # One shift kept: its parts are kept apart, and the pieces it leaves off their pairs mark it.
    step = Step(StepKind.SYNC, engine=SyncEngine.ALASS, settings=(("splits", "off"),))
    given = cut(tmp_path, step)
    given.output.parent.mkdir(parents=True, exist_ok=True)
    sync_runner({"alass": Alass(outcome(0.5, scale=1.0))}, lambda: Meaning(), "digest")(given, None)  # type: ignore[arg-type,dict-item]
    report = read_report(given.output)
    assert report is not None
    assert [round(shift, 2) for *_, shift in report.off_pairs] == [1.5, -3.5]
    assert [round(level, 2) for *_, level in report.unused] == [2.0, -3.0]
    assert report.needs_review


def test_where_the_pairs_agree_the_engines_doubt_is_set_aside(tmp_path: Path) -> None:
    given = drifted(tmp_path, 1.0)
    run_with(Engine(outcome(0.5, score=0.0, scale=1.0)), given, lambda: Meaning())
    report = read_report(given.output)
    assert report is not None
    assert (report.needs_review, report.doubt_set_aside, report.off_pairs) == (False, True, ())
    # Without the pairs the engine's doubt judges.
    run(Engine(outcome(0.5, score=0.0, scale=1.0)), given)
    report = read_report(given.output)
    assert report is not None
    assert (report.needs_review, report.doubt_set_aside) == (True, False)


def test_a_result_in_parts_is_not_compared_and_parts_worse_on_the_speech_are_kept_apart(tmp_path: Path) -> None:
    given = cut(tmp_path)
    run_with(Engine(outcome(0.5, scale=1.0)), given, lambda: Meaning())
    report = read_report(given.output)
    assert report is not None
    assert (len(report.parts), report.off_pairs, report.unused) == (2, (), ())
    source = read_cues(given.source)
    speech = tmp_path / "speech.map"
    speech.write_bytes(speech_map(*((cue.start + 0.5, cue.end + 0.5) for cue in source), length=900.0))
    run_with(Engine(outcome(0.5, scale=1.0)), replace(given, speech=speech), lambda: Meaning())
    report = read_report(given.output)
    assert report is not None
    assert (report.parts, len(report.unused), report.one_shift) == ((), 2, False)
    assert report.off_pairs


def test_a_subtitle_kept_as_it_was_is_judged_by_its_own_distance_from_the_pairs() -> None:
    base = found(outcome(offset=0.1, score=0.0), pairs_off=((0.0, 90.0, 0.1),), pairs_off_kept=((0.0, 90.0, 1.4),))
    report = judge(base, {})
    assert report.in_sync
    assert report.off_pairs == ((0.0, 90.0, 1.4),)
    assert report.needs_review
    assert not judge(replace(base, pairs_off_kept=((0.0, 90.0, 0.2),)), {}).needs_review


def shift_work(given: StepWork, *stretches: tuple[float, float, float]) -> StepWork:
    """The shift step after `given`'s sync, with the lines in each stretch of its pairs shifted as they ask."""
    cues = read_cues(given.output)
    shifts = [
        make_shift(cues, {n for n, c in enumerate(cues) if start <= c.start + 0.75 < end}, start, end, by, True)
        for start, end, by in stretches
    ]
    laid = json.dumps([[s.start, s.end, s.by, s.pairs, s.runs] for s in shifts if s is not None])
    step = Step(StepKind.SHIFT, settings=((SHIFTS, laid),))
    return replace(given, step=step, source=given.output, unsynced=given.source, output=given.output.parent / "s.srt")


def test_shifted_stretches_are_compared_with_their_pairs_again(tmp_path: Path) -> None:
    step = Step(StepKind.SYNC, engine=SyncEngine.ALASS, settings=(("splits", "off"),))
    given = cut(tmp_path, step)
    given.output.parent.mkdir(parents=True, exist_ok=True)
    sync_runner({"alass": Alass(outcome(0.5, scale=1.0))}, lambda: Meaning(), "digest")(given, None)  # type: ignore[arg-type,dict-item]
    found = read_report(given.output)
    assert found is not None
    shifted = shift_work(given, *found.off_pairs)
    shift_runner(shifted, None)
    report = read_report(shifted.output)
    assert report is not None
    assert (report.needs_review, report.off_pairs, report.shifted) == (False, (), 2)
    assert all(abs(off) < 0.1 for *_, off in report.read_pairs)
    # The sync's own report is as it was.
    assert read_report(given.output) == found
    # Without the reference a shifted stretch is read less its shift.
    first = shift_work(given, found.off_pairs[0])
    shift_runner(replace(first, reference=None), None)
    report = read_report(first.output)
    assert report is not None
    assert [round(off, 2) for *_, off in report.off_pairs] == [-3.5]
