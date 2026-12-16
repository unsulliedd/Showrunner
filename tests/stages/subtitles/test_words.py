"""The words heard in a video: the whole track in the reference's language, each hole in the language heard there,
kept as a file the re-split and the sync read; a model that does not open leaves a file that says why."""

from __future__ import annotations

import threading
from collections.abc import Callable
from pathlib import Path

import numpy as np

from showrunner.core.cue import Cue
from showrunner.core.language import Language
from showrunner.stages.subtitles.words import (
    NO_SPEECH,
    Heard,
    HeardSentence,
    HeardWord,
    HoleSpeech,
    hear,
    heard_sentences,
    read_heard,
    words_runner,
    write_heard,
)
from showrunner.tools.speech import RATE, Sentence, SpeechError, Word


class Model:
    """Hears one sentence a call, at a second into what it is given, in the language it is told; knows English only,
    and calls every stretch Spanish."""

    def __init__(self) -> None:
        self.heard: list[tuple[int, str]] = []

    def knows(self, language: str) -> bool:
        return language == "en"

    def language(self, samples: np.ndarray) -> tuple[str, float]:
        return "es", 0.9

    def hear(
        self,
        samples: np.ndarray,
        language: str,
        cancel: threading.Event | None = None,
        progress: Callable[[float], None] | None = None,
    ) -> list[Sentence]:
        self.heard.append((len(samples), language))
        if progress is not None:
            progress(1.0)
        word = Word(" Hola" if language == "es" else " Hello", 1.0, 1.4, 0.9)
        return [Sentence(1.0, 1.5, f" {word.text.strip()}.", 0.1, (word,))]


def test_the_track_is_heard_in_the_references_language_and_each_hole_in_its_own() -> None:
    model = Model()
    samples = np.zeros(60 * RATE, np.float32)
    shown: list[float] = []
    found = hear(model, samples, Language.parse("en"), [(20.0, 30.0)], progress=shown.append)  # type: ignore[arg-type]
    assert model.heard[0] == (60 * RATE, "en")
    assert found.words == (HeardWord("Hello", 1.0, 1.4),)
    # The hole is heard a second wider at each end, in the language heard there, its times counted from the video's
    # start.
    assert model.heard[1] == (12 * RATE, "es")
    assert found.holes == (HoleSpeech(20.0, 30.0, (HeardSentence(20.0, 20.5, "Hola.", 0.1),)),)
    assert shown[-1] == 1.0


def test_a_language_the_model_does_not_know_is_the_one_heard() -> None:
    model = Model()
    hear(model, np.zeros(RATE, np.float32), Language.parse("tr"), [])  # type: ignore[arg-type]
    assert model.heard == [(RATE, "es")]


def test_the_holes_alone_are_heard_without_the_track() -> None:
    model = Model()
    shown: list[float] = []
    samples = np.zeros(60 * RATE, np.float32)
    found = hear(model, samples, Language.parse("en"), [(20.0, 30.0)], progress=shown.append, whole=False)  # type: ignore[arg-type]
    assert model.heard == [(12 * RATE, "es")]
    assert found.words == ()
    assert len(found.holes) == 1
    assert shown == [1.0]


def test_the_words_file_is_read_as_written_and_holes_give_their_spoken_sentences(tmp_path: Path) -> None:
    path = tmp_path / "words.json"
    said = HeardSentence(20.0, 21.0, "Hola.", 0.1)
    noise = HeardSentence(22.0, 23.0, "Gracias.", NO_SPEECH)
    heard = Heard((HeardWord("Hello", 1.0, 1.4),), (HoleSpeech(19.0, 25.0, (said, noise)),))
    write_heard(path, heard)
    assert read_heard(path) == heard
    assert heard_sentences(path) == [Cue(20.0, 21.0, "Hola.")]
    assert read_heard(tmp_path / "none.json") is None
    assert heard_sentences(None) == []


def test_a_model_that_does_not_open_leaves_a_file_that_says_why(tmp_path: Path) -> None:
    def broken() -> Model:
        raise SpeechError("model.bin is missing")

    output = tmp_path / "words.json"
    run = words_runner(tmp_path / "ffmpeg", broken)  # type: ignore[arg-type]
    assert not run(tmp_path / "video.mkv", 0, 6, (), None, output, None, None)
    assert read_heard(output) == Heard(failed="model.bin is missing")
