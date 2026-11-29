"""Sound descriptions told from lines that hold words."""

from __future__ import annotations

from showrunner.core.cue import Cue
from showrunner.stages.subtitles.sounds import sound_only, without_sounds


def test_a_cue_of_descriptions_and_music_marks_only_is_a_sound() -> None:
    for text in ("[laughter]", "(gasps)", "♪", "♪ ♪", "- [door opens]\n- [thud]", "<i>[funeral music]</i>", "#"):
        assert sound_only(text), text


def test_a_cue_with_a_word_said_is_no_sound() -> None:
    for text in ("[laughter] Stop it!", "MAN: [sighs] Fine.", "♪ You guys are great ♪", "Hello.", "", "<i></i>", "..."):
        assert not sound_only(text), text


def test_only_the_cues_that_hold_words_are_kept() -> None:
    cues = [Cue(1.0, 2.0, "I hate them."), Cue(2.1, 3.0, "[laughter]")]
    assert without_sounds(cues) == cues[:1]
