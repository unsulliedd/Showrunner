"""The Turkish word analysis, with a stand-in for zeyrek: its readings matched to the words of the line by letters, a
sentence it fails on, and why a bundle does not open."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from showrunner.tools.turkish import TurkishError, TurkishWords, load


class Analyser:
    def __init__(self, *readings: tuple[str, str]) -> None:
        self._readings = [SimpleNamespace(word=word, pos=pos, morphemes=[pos]) for word, pos in readings]

    def disambiguate(self, text: str) -> list[Any]:
        return self._readings


def test_each_word_gets_its_morphemes_and_punctuation_none() -> None:
    analyser = Analyser(("Şimdi", "Adv"), (",", "Punc"), ("gidelim", "Verb"), (".", "Punc"))
    assert TurkishWords(analyser).morphemes(["Şimdi,", "gidelim."]) == [("Adv",), ("Verb",)]


def test_a_word_read_in_parts_takes_the_last_and_the_words_after_it_keep_their_own() -> None:
    analyser = Analyser(("5", "Num"), ("-", "Punc"), ("6", "Num"), ("adam", "Noun"), ("geldi", "Verb"))
    assert TurkishWords(analyser).morphemes(["-", "5-6", "♪", "adam", "geldi"]) == [
        (),
        ("Num",),
        (),
        ("Noun",),
        ("Verb",),
    ]


def test_words_left_unread_have_no_morphemes() -> None:
    assert TurkishWords(Analyser(("bir", "Det"))).morphemes(["bir", "adam"]) == [("Det",), ()]


def test_a_sentence_the_library_fails_on_is_told_so() -> None:
    class Fails:
        def disambiguate(self, text: str) -> list[Any]:
            raise ValueError("no reading")

    assert TurkishWords(Fails()).morphemes(["bir", "adam"]) is None


def test_a_bundle_opens_its_analyser_or_says_why_not(tmp_path: Path) -> None:
    folder = tmp_path / "turkish"
    analyser = Analyser(("bir", "Det"))
    library = SimpleNamespace(__file__=str(folder / "zeyrek" / "__init__.py"), MorphAnalyzer=lambda: analyser)
    assert load(folder, lambda name: library).morphemes(["bir"]) == [("Det",)]

    def missing(name: str) -> Any:
        raise ImportError(f"no module named {name}")

    with pytest.raises(TurkishError, match="zeyrek does not load: no module named zeyrek"):
        load(folder, missing)

    def broken() -> Any:
        raise OSError("the dictionary is gone")

    library.MorphAnalyzer = broken
    with pytest.raises(TurkishError, match="the analyser does not open: the dictionary is gone"):
        load(folder, lambda name: library)
