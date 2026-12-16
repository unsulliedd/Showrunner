"""The words said in a video, heard by the speech-to-text model: the whole audio track in the reference's language, each
word with its time, where a re-split starts lines on them; and each hole of the reference (speech it has no cue for) in
the language heard there, as sentences, which the sync lays a hole's lines on where no caption is burned into the
picture. Heard once per video and track and kept; a file of the holes alone, for syncs only, is kept apart from one of
the whole track.

A model that does not open leaves a file that says why, so the steps that read it say so, and it is not kept: the
next run tries again.
"""

from __future__ import annotations

import json
import tempfile
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from showrunner.core.cue import Cue
from showrunner.core.language import Language
from showrunner.tools.ffmpeg.audio import read_audio
from showrunner.tools.speech import RATE, SpeechError, SpeechModel

if TYPE_CHECKING:
    import numpy as np

# Raised when the words are heard another way, so words kept from before are heard again.
REVISION = 2
_WIDEN = 1.0  # seconds a hole is heard past each end, so its first and last words are whole
_MAIN = 0.9  # the share of the work the whole track takes, the holes the rest
# A sentence the model scores as no speech this much or more is left out of a hole, as Whisper's own guard against
# hearing words in noise.
NO_SPEECH = 0.6


@dataclass(frozen=True, slots=True)
class HeardWord:
    text: str
    start: float
    end: float


@dataclass(frozen=True, slots=True)
class HeardSentence:
    start: float
    end: float
    text: str
    no_speech: float


@dataclass(frozen=True, slots=True)
class HoleSpeech:
    start: float
    end: float
    sentences: tuple[HeardSentence, ...]


@dataclass(frozen=True, slots=True)
class Heard:
    words: tuple[HeardWord, ...] = ()  # none where only the holes were heard
    holes: tuple[HoleSpeech, ...] = ()
    failed: str = ""  # why the model did not hear, where it did not open


# Hears a video's words into `output`: the video, its audio track (counted among its audio tracks) and channels, the
# reference's holes, its language, and whether the whole track is heard or the holes alone. True where the words were
# heard and can be kept.
type WordsRunner = Callable[
    [Path, int, int | None, Sequence[tuple[float, float]], Language | None, Path, threading.Event | None,
     Callable[[float], None] | None, bool],
    bool,
]  # fmt: skip


def words_runner(ffmpeg: Path, model: Callable[[], SpeechModel]) -> WordsRunner:
    """The runner that reads the audio with ffmpeg and hears it with the model `model` opens."""

    def run(
        video: Path,
        audio: int,
        channels: int | None,
        holes: Sequence[tuple[float, float]],
        language: Language | None,
        output: Path,
        cancel: threading.Event | None,
        progress: Callable[[float], None] | None,
        whole: bool = True,
    ) -> bool:
        try:
            opened = model()
        except SpeechError as error:
            write_heard(output, Heard(failed=str(error)))
            return False
        samples = _samples(ffmpeg, video, audio, channels, output.parent, cancel)
        write_heard(output, hear(opened, samples, language, holes, cancel, progress, whole))
        return True

    return run


def hear(
    model: SpeechModel,
    samples: np.ndarray,
    language: Language | None,
    holes: Sequence[tuple[float, float]],
    cancel: threading.Event | None = None,
    progress: Callable[[float], None] | None = None,
    whole: bool = True,
) -> Heard:
    """Where `whole`, the words of `samples` in `language` (the one heard in the middle of the track where the model
    does not know it); and each hole's sentences in the language heard there."""
    words: tuple[HeardWord, ...] = ()
    share = _MAIN if whole else 0.0
    if whole:
        code = next((code for code in (language.codes if language else ()) if model.knows(code)), None)
        if code is None:
            middle = len(samples) // 2
            code, _ = model.language(samples[middle : middle + 30 * RATE])

        def main(fraction: float) -> None:
            if progress is not None:
                progress(fraction * share)

        sentences = model.hear(samples, code, cancel, main)
        words = tuple(
            HeardWord(word.text.strip(), word.start, word.end) for sentence in sentences for word in sentence.words
        )
    found: list[HoleSpeech] = []
    for number, (start, end) in enumerate(holes):
        first = max(0.0, start - _WIDEN)
        piece = samples[round(first * RATE) : round((end + _WIDEN) * RATE)]
        if not len(piece):
            continue
        said, _ = model.language(piece)
        heard = model.hear(piece, said, cancel)
        found.append(
            HoleSpeech(
                start,
                end,
                tuple(
                    HeardSentence(round(first + s.start, 3), round(first + s.end, 3), s.text.strip(), s.no_speech)
                    for s in heard
                ),
            )
        )
        if progress is not None:
            progress(share + (1 - share) * (number + 1) / len(holes))
    return Heard(words, tuple(found))


def _samples(
    ffmpeg: Path, video: Path, audio: int, channels: int | None, scratch: Path, cancel: threading.Event | None
) -> np.ndarray:
    """The audio track as the speech map reads it (its centre, or every channel mixed down), as floats."""
    import numpy as np

    scratch.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=scratch, ignore_cleanup_errors=True) as folder:
        raw = Path(folder) / "audio.raw"
        read_audio(ffmpeg, video, audio, channels, raw, cancel=cancel)
        return np.frombuffer(raw.read_bytes(), np.int16).astype(np.float32) / 32768.0


def read_heard(path: Path | None) -> Heard | None:
    """The words kept in `path`; None where there is no such file or it cannot be read."""
    if path is None:
        return None
    try:
        found = json.loads(path.read_text(encoding="utf-8"))
        return Heard(
            tuple(HeardWord(text, start, end) for text, start, end in found.get("words", ())),
            tuple(
                HoleSpeech(
                    hole["start"],
                    hole["end"],
                    tuple(HeardSentence(*sentence) for sentence in hole["sentences"]),
                )
                for hole in found.get("holes", ())
            ),
            found.get("failed", ""),
        )
    except (OSError, ValueError, TypeError, KeyError):
        return None


def heard_sentences(path: Path | None) -> list[Cue]:
    """The sentences heard in the reference's holes, as cues in order, those heard as no speech left out; none where
    the words were not heard."""
    heard = read_heard(path)
    if heard is None:
        return []
    found = [
        Cue(sentence.start, sentence.end, sentence.text)
        for hole in heard.holes
        for sentence in hole.sentences
        if sentence.no_speech < NO_SPEECH and sentence.text and sentence.end > sentence.start
    ]
    return sorted(found, key=lambda cue: cue.start)


def write_heard(path: Path, heard: Heard) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    found = {
        "words": [[word.text, word.start, word.end] for word in heard.words],
        "holes": [
            {
                "start": hole.start,
                "end": hole.end,
                "sentences": [[s.start, s.end, s.text, s.no_speech] for s in hole.sentences],
            }
            for hole in heard.holes
        ],
        "failed": heard.failed,
    }
    path.write_text(json.dumps(found, ensure_ascii=False), encoding="utf-8")
