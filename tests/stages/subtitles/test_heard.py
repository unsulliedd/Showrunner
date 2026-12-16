"""Re-split's reference started on the heard words: each chained cue starts at its first word's heard start, a cue
after a pause stays, the order holds, and a later start leaves a cue at least a second."""

from __future__ import annotations

from pathlib import Path

from showrunner.core.cue import Cue
from showrunner.stages.subtitles.heard import SHORTEST, first_words, read_report, started, write_report
from showrunner.stages.subtitles.words import HeardWord


def heard(*words: tuple[str, float]) -> list[HeardWord]:
    return [HeardWord(text, start, start + 0.2) for text, start in words]


REFERENCE = [
    Cue(10.0, 12.0, "Hello there."),
    Cue(12.1, 14.5, "How are you?"),
    Cue(16.0, 18.0, "Fine, thanks."),
]


def test_each_cue_whose_first_word_was_heard_gets_its_heard_start() -> None:
    words = heard(("hello", 10.1), ("there", 10.5), ("how", 12.6), ("are", 12.9), ("you", 13.1), ("fine", 16.05))
    assert first_words(REFERENCE, words) == {0: 10.1, 1: 12.6, 2: 16.05}
    # A word heard far from its cue is no match for it.
    assert 2 not in first_words(REFERENCE, heard(("hello", 10.1), ("fine", 40.0)))
    # A cue that opens with a speaker's dash or a note does not open on a word.
    spoken = [Cue(10.0, 12.0, "- Hello there."), Cue(12.1, 14.0, "♪ La la la ♪")]
    assert first_words(spoken, heard(("hello", 10.4), ("la", 12.5))) == {}


def test_a_chained_cue_starts_at_its_first_heard_word() -> None:
    words = heard(("hello", 10.1), ("how", 12.6), ("fine", 16.6))
    begun = started(REFERENCE, words, [False] * 3)
    assert [cue.start for cue in begun.cues] == [10.0, 12.6, 16.0]
    assert begun.moved == frozenset({1})


def test_a_cue_after_a_pause_or_near_its_word_keeps_its_start() -> None:
    # 16.0 follows 14.5 by 1.5 s: a pause, which the starts step has already moved to the speech.
    assert started(REFERENCE, heard(("fine", 16.6)), [False] * 3).moved == frozenset()
    # Within 0.2 s of its word: as it is.
    assert started(REFERENCE, heard(("how", 12.25)), [False] * 3).moved == frozenset()


def test_a_cue_after_a_mumble_counts_as_chained() -> None:
    reference = [Cue(10.0, 12.0, "Mrph rmph!"), Cue(13.0, 15.0, "Yeah, I think so.")]
    begun = started(reference, heard(("yeah", 11.6), ("i", 13.1)), [True, False])
    assert begun.cues[1].start == 11.6
    # The mumble before it now ends where the word is heard.
    assert begun.cues[0].end == 11.6


def test_the_order_holds_and_a_later_start_leaves_the_cue_a_second() -> None:
    reference = [Cue(10.0, 12.0, "One two."), Cue(12.1, 13.5, "Three four."), Cue(13.6, 15.0, "Five.")]
    # Heard past the next cue's start: not taken.
    assert started(reference, heard(("three", 13.8)), [False] * 3).moved == frozenset()
    # 0.4 s later would leave the cue 1.0 s: taken; 0.5 s later would leave 0.9 s: not.
    assert SHORTEST == 1.0
    assert started(reference, heard(("three", 12.5)), [False] * 3).moved == frozenset({1})
    assert started(reference, heard(("three", 12.6)), [False] * 3).moved == frozenset()


def test_no_words_leave_the_reference_as_it_is() -> None:
    begun = started(REFERENCE, [], [False] * 3)
    assert begun.cues == tuple(REFERENCE)
    assert begun.moved == frozenset()


def test_the_report_says_the_lines_started_or_why_none_were(tmp_path: Path) -> None:
    output = tmp_path / "result.srt"
    assert read_report(output) is None
    write_report(output, 12)
    assert read_report(output) == (12, "")
    write_report(output, failed="model.bin is missing")
    assert read_report(output) == (0, "model.bin is missing")
