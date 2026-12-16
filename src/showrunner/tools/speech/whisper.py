"""Speech to text: Whisper `small`, as converted for CTranslate2 by Systran, hears the words of an audio track with the
time each is said. The model, CTranslate2 and its tokenizer library come as one bundle the app installs.

The features, the decoding of each 30-second window and the word times follow faster-whisper 1.2.1 (MIT, Copyright (c)
2023 SYSTRAN), with the choices measured on real files fixed: one temperature (0), five beams, no conditioning on the
text before, timestamps per word. faster-whisper itself is not used: importing it imports an audio decoder and a model
downloader the app has no use for.
"""

from __future__ import annotations

import importlib
import string
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from showrunner.tools.bundled import BundledError, import_from
from showrunner.tools.process import ProcessCancelledError

if TYPE_CHECKING:
    import numpy as np

CTRANSLATE2 = "ctranslate2"
CTRANSLATE2_VERSION = "4.9.3"
TOKENIZERS = "tokenizers"
TOKENIZERS_VERSION = "0.23.3"
MODEL = "model.bin"
FILES = ("config.json", MODEL, "tokenizer.json", "vocabulary.txt")

RATE = 16000  # samples a second, mono, as the speech map's audio is read
_HOP = 160  # samples a feature frame: 100 frames a second
_FFT = 400
_WINDOW = 3000  # feature frames a window: 30 s
_FRAMES_A_SECOND = RATE // _HOP
_TOKENS_A_SECOND = RATE // (_HOP * 2)  # the encoder halves the frames
_TIME_STEP = 0.02  # seconds a timestamp token stands for
_LONGEST = 448  # tokens the decoder writes at most
_BEAMS = 5
_FIRST_TIMESTAMP = round(1.0 / _TIME_STEP)  # a window's first text starts within its first second
# A window the model calls silent (no speech over 0.6) is skipped, unless its text is likely (log probability over -1).
_NO_SPEECH, _LIKELY = 0.6, -1.0
_LEADING = "\"'“¿([{-"
_TRAILING = "\"'.。,，!！?？:：”)]}、"  # noqa: RUF001
_SENTENCE_ENDS = ".。!！?？"  # noqa: RUF001
# Languages written without spaces, whose words are split where the tokens make whole characters.
_UNSPACED = frozenset({"zh", "ja", "th", "lo", "my", "yue"})
_SUPPRESSED = '"#()*+/:;<=>@[\\]^_`{|}~「」『』'
_SUPPRESSED_RUNS = "<< >> <<< >>> -- --- -( -[ (' (\" (( )) ((( ))) [[ ]] {{ }} ♪♪ ♪♪♪"
_NOTES = "♩♪♫♬♭♮♯"


class SpeechError(Exception):
    """The bundle could not be imported or opened."""


@dataclass(frozen=True, slots=True)
class Word:
    text: str  # as written, with its leading space and punctuation
    start: float
    end: float
    probability: float


@dataclass(frozen=True, slots=True)
class Sentence:
    """A stretch of speech the model wrote as one, with its words."""

    start: float
    end: float
    text: str
    no_speech: float  # how sure the model was that its window held no speech
    words: tuple[Word, ...] = field(default=())


def libraries(folder: Path, importer: Callable[[str], Any] = importlib.import_module) -> tuple[Any, Any]:
    """CTranslate2 and tokenizers, imported from the bundle in `folder` (tokenizers perhaps from another bundle that
    loaded it first). Raises `SpeechError` with the reason where either does not load."""
    try:
        runtime = import_from(CTRANSLATE2, folder, CTRANSLATE2_VERSION, importer)
        tokenizers = import_from(TOKENIZERS, folder, TOKENIZERS_VERSION, importer)
    except BundledError as error:
        raise SpeechError(str(error)) from error
    return runtime, tokenizers


def load(folder: Path, importer: Callable[[str], Any] = importlib.import_module) -> SpeechModel:
    """The model of the bundle in `folder`, opened to run on the processor. Raises `SpeechError` with the reason where
    it cannot be."""
    for name in FILES:
        if not (folder / name).is_file():
            raise SpeechError(f"{name} is missing")
    runtime, tokenizers = libraries(folder, importer)
    try:
        tokenizer = tokenizers.Tokenizer.from_file(str(folder / "tokenizer.json"))
    except Exception as error:
        raise SpeechError(f"the tokenizer does not open: {error}") from error
    try:
        whisper = runtime.models.Whisper(str(folder), device="cpu", compute_type="int8")
    except Exception as error:
        raise SpeechError(f"the model does not open: {error}") from error
    return SpeechModel(whisper, tokenizer, runtime.StorageView.from_array)


class SpeechModel:
    """An opened model. `hear` gives the sentences of a stretch of audio, each with its words and their times."""

    def __init__(self, whisper: Any, tokenizer: Any, storage: Callable[[Any], Any]) -> None:
        self._whisper = whisper
        self._tokens = _Tokens(tokenizer)
        self._storage = storage
        self._filters = _mel_filters(int(getattr(whisper, "n_mels", 80)))

    def knows(self, language: str) -> bool:
        """Whether the model hears `language`, by Whisper's code for it."""
        return self._tokens.tokenizer.token_to_id(f"<|{language}|>") is not None

    def language(self, samples: np.ndarray) -> tuple[str, float]:
        """The language most likely said in the first 30 s of `samples` (an ISO 639-1 code, as Whisper names it), and
        how sure the model is of it."""
        encoded = self._encode(_padded(self._features(samples)[:, :_WINDOW]))
        token, probability = self._whisper.detect_language(encoded)[0][0]
        return token[2:-2], float(probability)

    def hear(
        self,
        samples: np.ndarray,
        language: str,
        cancel: threading.Event | None = None,
        progress: Callable[[float], None] | None = None,
    ) -> list[Sentence]:
        """The sentences said in `samples` (float, 16 kHz, mono) in `language`, with times from the start of
        `samples`, in order. Cancel is checked before each 30-second window."""
        features = self._features(samples)
        tokens = self._tokens.speaking(language)
        prompt = tokens.start
        suppressed = tokens.suppressed
        frames = features.shape[-1] - 1
        found: list[Sentence] = []
        seek, last_said = 0, 0.0
        while seek < frames:
            if cancel is not None and cancel.is_set():
                raise ProcessCancelledError("cancelled", ["speech"])
            offset = seek / _FRAMES_A_SECOND
            size = min(_WINDOW, frames - seek)
            encoded = self._encode(_padded(features[:, seek : seek + size]))
            result = self._whisper.generate(
                encoded,
                [prompt],
                beam_size=_BEAMS,
                patience=1,
                length_penalty=1,
                repetition_penalty=1,
                no_repeat_ngram_size=0,
                max_length=_LONGEST,
                return_scores=True,
                return_no_speech_prob=True,
                suppress_blank=True,
                suppress_tokens=suppressed,
                max_initial_timestamp_index=_FIRST_TIMESTAMP,
            )[0]
            written = list(result.sequences_ids[0])
            likely = result.scores[0] * len(written) / (len(written) + 1)
            if result.no_speech_prob > _NO_SPEECH and likely <= _LIKELY:
                seek += size
                continue
            parts, seek, single_end = _parts(tokens, written, offset, size, seek)
            last_said = self._timed(parts, tokens, encoded, size, last_said)
            if not single_end and (end := _last_end(parts)) is not None and end > offset:
                seek = round(end * _FRAMES_A_SECOND)
            if (end := _last_end(parts)) is not None:
                last_said = end
            for part in parts:
                text = tokens.decode(part["tokens"])
                if part["start"] == part["end"] or not text.strip():
                    continue
                words = tuple(Word(w["word"], w["start"], w["end"], w["probability"]) for w in part["words"])
                found.append(Sentence(part["start"], part["end"], text, float(result.no_speech_prob), words))
            if progress is not None:
                progress(min(seek, frames) / max(frames, 1))
        return found

    def _features(self, samples: np.ndarray) -> np.ndarray:
        """The log-mel features of `samples`, a frame every 10 ms (Whisper's own front end)."""
        import numpy as np

        audio = np.pad(np.asarray(samples, np.float32), (0, _HOP))
        window = np.hanning(_FFT + 1)[:-1].astype(np.float32)
        padded = np.pad(audio, (_FFT // 2, _FFT // 2), mode="reflect")
        count = 1 + (len(padded) - _FFT) // _HOP
        frames = np.lib.stride_tricks.as_strided(
            padded, (count, _FFT), (_HOP * padded.strides[0], padded.strides[0]), writeable=False
        )
        spectrum = np.fft.rfft(frames * window, n=_FFT, axis=-1).T.astype(np.complex64)
        power = np.abs(spectrum[:, :-1]) ** 2
        mel = np.log10(np.clip(self._filters @ power, 1e-10, None))
        mel = np.maximum(mel, mel.max() - 8.0)
        return ((mel + 4.0) / 4.0).astype(np.float32)

    def _encode(self, window: np.ndarray) -> Any:
        import numpy as np

        return self._whisper.encode(self._storage(np.ascontiguousarray(window[None])), to_cpu=False)

    def _timed(
        self, parts: list[dict[str, Any]], tokens: _Language, encoded: Any, frames: int, last_said: float
    ) -> float:
        """Each part of a window given its words with their times; where the speech was last heard, after it."""
        import numpy as np

        text = [token for part in parts for token in part["tokens"] if token < tokens.eot]
        alignment = self._aligned(tokens, text, encoded, frames)
        durations = np.array([w["end"] - w["start"] for w in alignment])
        durations = durations[durations.nonzero()]
        median = min(0.7, float(np.median(durations))) if len(durations) else 0.0
        longest = median * 2
        if len(durations):
            # A word next to a sentence end can soak up the pause after it: none is held over twice the median.
            for at in range(1, len(alignment)):
                if alignment[at]["end"] - alignment[at]["start"] > longest:
                    if alignment[at]["word"] in _SENTENCE_ENDS:
                        alignment[at]["end"] = alignment[at]["start"] + longest
                    elif alignment[at - 1]["word"] in _SENTENCE_ENDS:
                        alignment[at]["start"] = alignment[at]["end"] - longest
        _merge_punctuation(alignment)
        offset = parts[0]["seek"] / _FRAMES_A_SECOND if parts else 0.0
        index = 0
        for part in parts:
            count = len([token for token in part["tokens"] if token < tokens.eot])
            taken, words = 0, []
            while index < len(alignment) and taken < count:
                timing = alignment[index]
                if timing["word"]:
                    words.append(
                        {
                            "word": timing["word"],
                            "start": round(offset + timing["start"], 2),
                            "end": round(offset + timing["end"], 2),
                            "probability": timing["probability"],
                        }
                    )
                taken += len(timing["tokens"])
                index += 1
            if words:
                _bound_first(words, last_said, median, longest)
                if part["start"] < words[0]["end"] and part["start"] - 0.5 > words[0]["start"]:
                    words[0]["start"] = max(0, min(words[0]["end"] - median, part["start"]))
                else:
                    part["start"] = words[0]["start"]
                if part["end"] > words[-1]["start"] and part["end"] + 0.5 < words[-1]["end"]:
                    words[-1]["end"] = max(words[-1]["start"] + median, part["end"])
                else:
                    part["end"] = words[-1]["end"]
                last_said = part["end"]
            part["words"] = words
        return last_said

    def _aligned(self, tokens: _Language, text: list[int], encoded: Any, frames: int) -> list[dict[str, Any]]:
        """Each word of `text` with when it starts and ends in the window, from the model's attention to the audio."""
        import numpy as np

        if not text:
            return []
        result = self._whisper.align(encoded, tokens.start, [text], frames, median_filter_width=7)[0]
        text_at = np.array([pair[0] for pair in result.alignments])
        time_at = np.array([pair[1] for pair in result.alignments])
        words, word_tokens = tokens.words([*text, tokens.eot])
        if len(word_tokens) <= 1:
            return []
        bounds = np.pad(np.cumsum([len(t) for t in word_tokens[:-1]]), (1, 0))
        jumps = np.pad(np.diff(text_at), (1, 0), constant_values=1).astype(bool)
        times = time_at[jumps] / _TOKENS_A_SECOND
        probabilities = result.text_token_probs
        return [
            {
                "word": word,
                "tokens": word_token,
                "start": float(times[start]),
                "end": float(times[end]),
                "probability": float(np.mean(probabilities[start:end])),
            }
            for word, word_token, start, end in zip(words, word_tokens, bounds[:-1], bounds[1:], strict=False)
        ]


class _Tokens:
    """The tokenizer, with the special tokens Whisper's prompts are made of."""

    def __init__(self, tokenizer: Any) -> None:
        self.tokenizer = tokenizer
        self.eot = tokenizer.token_to_id("<|endoftext|>")
        self.timestamp_begin = tokenizer.token_to_id("<|notimestamps|>") + 1
        ids = ("<|startoftranscript|>", "<|transcribe|>", "<|translate|>", "<|startofprev|>", "<|startoflm|>")
        self.sot, self.transcribe, translate, previous, lm = (tokenizer.token_to_id(name) for name in ids)
        no_speech = tokenizer.token_to_id("<|nospeech|>") or tokenizer.token_to_id("<|nocaptions|>")
        self.suppressed = tuple(sorted({*self._non_speech(), self.transcribe, translate, self.sot, previous, lm,
                                        no_speech}))  # fmt: skip

    def speaking(self, language: str) -> _Language:
        found = self.tokenizer.token_to_id(f"<|{language}|>")
        if found is None:
            raise SpeechError(f"the model does not know the language {language}")
        return _Language(self, language, [self.sot, found, self.transcribe])

    def encode(self, text: str) -> list[int]:
        return list(self.tokenizer.encode(text, add_special_tokens=False).ids)

    def _non_speech(self) -> set[int]:
        """Speaker tags, notes and sound marks the model is kept from writing; hyphens and quotes between words stay."""
        found = {self.encode(" -")[0], self.encode(" '")[0]}
        for symbol in [*_SUPPRESSED, *_SUPPRESSED_RUNS.split(), *_NOTES]:
            for tokens in (self.encode(symbol), self.encode(" " + symbol)):
                if len(tokens) == 1 or symbol in _NOTES:
                    found.add(tokens[0])
        return found


@dataclass(frozen=True, slots=True)
class _Language:
    """The tokens for one language: its prompt, and the words its tokens make."""

    tokens: _Tokens
    code: str
    start: list[int]

    @property
    def eot(self) -> int:
        return self.tokens.eot

    @property
    def timestamp_begin(self) -> int:
        return self.tokens.timestamp_begin

    @property
    def suppressed(self) -> tuple[int, ...]:
        return self.tokens.suppressed

    def decode(self, tokens: Sequence[int]) -> str:
        return str(self.tokens.tokenizer.decode([token for token in tokens if token < self.eot]))

    def _decode_timed(self, tokens: Sequence[int]) -> str:
        parts: list[str] = []
        run: list[int] = []
        for token in tokens:
            if token >= self.timestamp_begin:
                parts += [self.tokens.tokenizer.decode(run), f"<|{(token - self.timestamp_begin) * _TIME_STEP:.2f}|>"]
                run = []
            else:
                run.append(token)
        return "".join([*parts, self.tokens.tokenizer.decode(run)])

    def words(self, tokens: list[int]) -> tuple[list[str], list[list[int]]]:
        pieces, piece_tokens = self._unicode(tokens)
        if self.code in _UNSPACED:
            return pieces, piece_tokens
        words: list[str] = []
        word_tokens: list[list[int]] = []
        for piece, these in zip(pieces, piece_tokens, strict=True):
            if these[0] >= self.eot or piece.startswith(" ") or piece.strip() in string.punctuation or not words:
                words.append(piece)
                word_tokens.append(list(these))
            else:
                words[-1] += piece
                word_tokens[-1].extend(these)
        return words, word_tokens

    def _unicode(self, tokens: list[int]) -> tuple[list[str], list[list[int]]]:
        """The tokens cut where they decode to whole characters."""
        whole = self._decode_timed(tokens)
        replacement = "�"
        words: list[str] = []
        word_tokens: list[list[int]] = []
        current: list[int] = []
        offset = 0
        for token in tokens:
            current.append(token)
            decoded = self._decode_timed(current)
            at = decoded.find(replacement)
            if at < 0 or (at + offset < len(whole) and whole[at + offset] == replacement):
                words.append(decoded)
                word_tokens.append(current)
                current = []
                offset += len(decoded)
        return words, word_tokens


def _parts(
    tokens: _Language, written: list[int], offset: float, size: int, seek: int
) -> tuple[list[dict[str, Any]], int, bool]:
    """A window's text cut into its parts at the timestamps the model wrote, where the next window starts, and whether
    the text ends on a single timestamp (nothing said after it)."""
    begin = tokens.timestamp_begin
    single_end = len(written) >= 2 and written[-2] < begin <= written[-1]
    pairs = [at for at in range(1, len(written)) if written[at] >= begin and written[at - 1] >= begin]
    parts: list[dict[str, Any]] = []
    start_seek = seek
    if pairs:
        cuts = [*pairs, len(written)] if single_end else pairs
        last = 0
        for cut in cuts:
            piece = written[last:cut]
            parts.append(
                {
                    "seek": start_seek,
                    "start": offset + (piece[0] - begin) * _TIME_STEP,
                    "end": offset + (piece[-1] - begin) * _TIME_STEP,
                    "tokens": piece,
                }
            )
            last = cut
        seek += size if single_end else (written[last - 1] - begin) * 2
    else:
        stamps = [token for token in written if token >= begin]
        duration = size / _FRAMES_A_SECOND
        if stamps and stamps[-1] != begin:
            duration = (stamps[-1] - begin) * _TIME_STEP
        parts.append({"seek": start_seek, "start": offset, "end": offset + duration, "tokens": written})
        seek += size
    return parts, seek, single_end


def _last_end(parts: list[dict[str, Any]]) -> float | None:
    return next(
        (w["end"] for part in reversed(parts) for w in reversed(part.get("words", []))),
        parts[-1]["end"] if parts else None,
    )


def _bound_first(words: list[dict[str, Any]], last_said: float, median: float, longest: float) -> None:
    """The first word after a pause held to twice the median word, as its start can stretch back into the pause."""
    first = words[0]
    if first["end"] - last_said <= median * 4:
        return
    if not (
        first["end"] - first["start"] > longest or (len(words) > 1 and words[1]["end"] - first["start"] > longest * 2)
    ):
        return
    if len(words) > 1 and words[1]["end"] - words[1]["start"] > longest:
        boundary = max(words[1]["end"] / 2, words[1]["end"] - longest)
        first["end"] = words[1]["start"] = boundary
    first["start"] = max(0, first["end"] - longest)


def _merge_punctuation(alignment: list[dict[str, Any]]) -> None:
    """Opening punctuation joined to the word after it, closing punctuation to the word before."""
    at, to = len(alignment) - 2, len(alignment) - 1
    while at >= 0:
        before, after = alignment[at], alignment[to]
        if before["word"].startswith(" ") and before["word"].strip() in _LEADING:
            after["word"] = before["word"] + after["word"]
            after["tokens"] = before["tokens"] + after["tokens"]
            before["word"], before["tokens"] = "", []
        else:
            to = at
        at -= 1
    at, to = 0, 1
    while to < len(alignment):
        before, after = alignment[at], alignment[to]
        if not before["word"].endswith(" ") and after["word"] in _TRAILING:
            before["word"] = before["word"] + after["word"]
            before["tokens"] = before["tokens"] + after["tokens"]
            after["word"], after["tokens"] = "", []
        else:
            at = to
        to += 1


def _padded(features: np.ndarray) -> np.ndarray:
    """A window of features cut or padded to 30 s, as the encoder takes."""
    import numpy as np

    if features.shape[-1] > _WINDOW:
        return features[:, :_WINDOW]
    return np.pad(features, ((0, 0), (0, _WINDOW - features.shape[-1])))


def _mel_filters(count: int) -> np.ndarray:
    """The mel filter bank Whisper's features use (Slaney's scale, `count` bands)."""
    import numpy as np

    frequencies = np.fft.rfftfreq(n=_FFT, d=1.0 / RATE)
    mels = np.linspace(0.0, 45.245640471924965, count + 2)
    hertz = 200.0 / 3 * mels
    logarithmic = mels >= 15.0
    hertz[logarithmic] = 1000.0 * np.exp(np.log(6.4) / 27.0 * (mels[logarithmic] - 15.0))
    spacing = np.diff(hertz)
    ramps = hertz.reshape(-1, 1) - frequencies.reshape(1, -1)
    lower = -ramps[:-2] / np.expand_dims(spacing[:-1], axis=1)
    upper = ramps[2:] / np.expand_dims(spacing[1:], axis=1)
    weights = np.maximum(0, np.minimum(lower, upper))
    weights *= np.expand_dims(2.0 / (hertz[2 : count + 2] - hertz[:count]), axis=1)
    return weights.astype(np.float32)
