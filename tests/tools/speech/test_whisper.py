"""The speech-to-text runner's own parts: Whisper's features and filter bank, a window's text cut at its timestamps,
punctuation joined to its words, the words a run of tokens makes; and why a bundle does not open."""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any, ClassVar

import numpy as np
import pytest

from showrunner.tools.speech import SpeechError, load, whisper


def test_the_filter_bank_has_a_band_per_mel_over_the_spectrum() -> None:
    filters = whisper._mel_filters(80)
    assert filters.shape == (80, 201)
    assert (filters >= 0).all()
    assert (filters.sum(axis=1) > 0).all()


def test_the_features_are_a_frame_every_ten_milliseconds_and_scaled_as_whisper_s() -> None:
    model = whisper.SpeechModel(SimpleNamespace(n_mels=80), Tokenizer(), lambda array: array)
    tone = np.sin(2 * np.pi * 440 * np.arange(whisper.RATE) / whisper.RATE).astype(np.float32)
    features = model._features(tone)
    assert features.shape == (80, 101)
    assert features.max() - features.min() <= 2.0  # 8 decades of power, scaled by a quarter
    assert whisper._padded(features).shape == (80, 3000)


class Tokenizer:
    """Whisper's special tokens at their real ids; a text token per letter, its id the letter's code."""

    SPECIAL: ClassVar[dict[str, int]] = {
        "<|endoftext|>": 50257,
        "<|startoftranscript|>": 50258,
        "<|en|>": 50259,
        "<|translate|>": 50358,
        "<|transcribe|>": 50359,
        "<|startoflm|>": 50360,
        "<|startofprev|>": 50361,
        "<|nospeech|>": 50362,
        "<|notimestamps|>": 50363,
    }

    def token_to_id(self, name: str) -> int | None:
        return self.SPECIAL.get(name)

    def encode(self, text: str, add_special_tokens: bool = False) -> Any:
        return SimpleNamespace(ids=[ord(char) for char in text])

    def decode(self, ids: list[int], skip_special_tokens: bool = True) -> str:
        return "".join(chr(token) for token in ids if token < 50257)


def test_a_window_is_cut_into_parts_at_its_timestamps() -> None:
    tokens = whisper._Tokens(Tokenizer()).speaking("en")
    begin = tokens.timestamp_begin
    # <0.00> Hi <1.00><1.50> Yo <2.00>: two parts, a single timestamp at the end, so the next window starts after it.
    written = [begin, ord("H"), ord("i"), begin + 50, begin + 75, ord("Y"), ord("o"), begin + 100]
    parts, seek, single = whisper._parts(tokens, written, 10.0, 3000, 1000)
    assert single
    assert [(part["start"], part["end"]) for part in parts] == [(10.0, 11.0), (11.5, 12.0)]
    assert seek == 4000
    assert tokens.decode(parts[1]["tokens"]) == "Yo"
    # Without timestamps the window is one part as long as its text says.
    parts, seek, _ = whisper._parts(tokens, [ord("H"), begin + 40], 0.0, 3000, 0)
    assert [(part["start"], part["end"]) for part in parts] == [(0.0, 0.8)]


def test_the_words_of_a_run_of_tokens_split_at_spaces() -> None:
    tokens = whisper._Tokens(Tokenizer()).speaking("en")
    words, word_tokens = tokens.words([ord(c) for c in " Hi you"] + [tokens.eot])
    assert words == [" Hi", " you", ""]
    assert word_tokens[0] == [ord(" "), ord("H"), ord("i")]


def test_punctuation_joins_the_word_it_belongs_to() -> None:
    alignment = [
        {"word": ' "', "tokens": [1]},
        {"word": " Hi", "tokens": [2]},
        {"word": "!", "tokens": [3]},
        {"word": " you", "tokens": [4]},
    ]
    whisper._merge_punctuation(alignment)
    assert [entry["word"] for entry in alignment] == ["", ' " Hi!', "", " you"]
    assert alignment[1]["tokens"] == [1, 2, 3]


def test_the_suppressed_tokens_hold_the_task_and_sound_marks() -> None:
    found = whisper._Tokens(Tokenizer())
    assert {50359, 50358, 50258, 50361, 50360, 50362} <= set(found.suppressed)
    assert ord("♪") in found.suppressed


def test_a_bundle_without_its_files_or_libraries_does_not_open(tmp_path: Path) -> None:
    with pytest.raises(SpeechError, match=r"config\.json is missing"):
        load(tmp_path)
    for name in whisper.FILES:
        (tmp_path / name).write_text("x")

    def broken(name: str) -> Any:
        raise ImportError(f"no {name}")

    sys.modules.pop("ctranslate2", None)
    with pytest.raises(SpeechError, match="ctranslate2 does not load"):
        load(tmp_path, broken)
