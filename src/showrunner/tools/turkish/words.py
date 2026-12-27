"""The word analysis of Turkish: zeyrek, a port of Zemberek's, which reads the morphemes of each word (its class, case,
person and tense) by rules and a dictionary, and picks the reading that fits its sentence. No language model: an
episode's sentences take under a second. It and its compiled core come as one bundle the app installs into its tools
folder.

Opening the analyser reads its dictionary, so a job that needs it does so; the dependency check only imports it.
"""

from __future__ import annotations

import importlib
import re
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, Protocol

from showrunner.tools.bundled import BundledError, import_from

ZEYREK = "zeyrek"
ZEYREK_VERSION = "1.1.0"
_MARKS = re.compile(r"[^\w]")


class TurkishError(Exception):
    """The bundle could not be imported or opened."""


class Reading(Protocol):
    """What the app reads of zeyrek's `Parse`: a word, or a punctuation mark, as its sentence reads it."""

    @property
    def word(self) -> str: ...
    @property
    def pos(self) -> str: ...
    @property
    def morphemes(self) -> Sequence[str]: ...


class Analyser(Protocol):
    """What the app needs of zeyrek's analyser; tests pass their own."""

    def disambiguate(self, text: str, /) -> Sequence[Reading]: ...


class TurkishWords:
    """An opened analyser: `morphemes` reads the words of a sentence."""

    def __init__(self, analyser: Analyser) -> None:
        self._analyser = analyser

    def morphemes(self, words: Sequence[str]) -> list[tuple[str, ...]] | None:
        """The morphemes of each word, in the order given; empty for a word the analyser does not know. None where it
        fails on the sentence."""
        try:
            readings = [reading for reading in self._analyser.disambiguate(" ".join(words)) if reading.pos != "Punc"]
        except Exception:  # whatever a sentence breaks in the library, the lines are cut without it
            return None
        # The analyser cuts a sentence into words its own way ("5-6" is two), so its words are matched by letters.
        found: list[tuple[str, ...]] = [()] * len(words)
        ends, at = _ends(words), 0
        done = 0
        for reading in readings:
            while at < len(words) and done >= ends[at]:
                at += 1
            if at == len(words):
                break
            found[at] = tuple(reading.morphemes)
            done += len(_MARKS.sub("", reading.word))
        return found


def _ends(words: Sequence[str]) -> list[int]:
    """The letters up to the end of each word."""
    ends, total = [], 0
    for word in words:
        total += len(_MARKS.sub("", word))
        ends.append(total)
    return ends


def library(folder: Path, importer: Callable[[str], Any] = importlib.import_module) -> Any:
    """zeyrek, imported from the bundle in `folder`. Raises `TurkishError` with the reason where it does not load."""
    try:
        return import_from(ZEYREK, folder, ZEYREK_VERSION, importer)
    except BundledError as error:
        raise TurkishError(str(error)) from error


def load(folder: Path, importer: Callable[[str], Any] = importlib.import_module) -> TurkishWords:
    """The analyser of the bundle in `folder`, opened. Raises `TurkishError` with the reason where it cannot be."""
    zeyrek = library(folder, importer)
    try:
        return TurkishWords(zeyrek.MorphAnalyzer())
    except Exception as error:
        raise TurkishError(f"the analyser does not open: {error}") from error
