"""The meaning model's runner, with a stand-in tokenizer and session: texts batched by length and returned in order,
pooled over their real tokens and normalised, Cancel between batches; and why a bundle does not open."""

from __future__ import annotations

import sys
import threading
from collections.abc import Sequence
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest

from showrunner.tools.meaning import MeaningError, MeaningModel, load, model
from showrunner.tools.process import ProcessCancelledError


class Tokenizer:
    """One token a word; a word's id is its length plus one, so padding (id 1) is never a word."""

    def __init__(self) -> None:
        self.batches: list[list[str]] = []

    def encode_batch(self, texts: list[str]) -> list[Any]:
        self.batches.append(texts)
        return [SimpleNamespace(ids=[len(word) + 1 for word in text.split()]) for text in texts]


class Session:
    """Each token's vector is (its id, 1): padding pooled in would change the first part of the mean."""

    def run(self, output_names: None, feed: dict[str, Any]) -> Sequence[Any]:
        ids = feed["input_ids"].astype(np.float32)
        assert feed["token_type_ids"].shape == ids.shape
        return [np.stack([ids, np.ones_like(ids)], axis=-1)]


def test_each_text_gets_its_pooled_normalised_vector_in_the_order_given() -> None:
    tokenizer = Tokenizer()
    found = MeaningModel(Session(), tokenizer).vectors(["a bbb", "cc", "a bbb cccc dd"])
    # "query: " is one word of 6 letters, id 7: "a bbb" is ids 7, 2, 4.
    expected = np.array([[13 / 3, 1.0], [(7 + 3) / 2, 1.0], [(7 + 2 + 4 + 5 + 3) / 5, 1.0]])
    expected /= np.linalg.norm(expected, axis=1, keepdims=True)
    assert np.allclose(found, expected, atol=1e-6)
    assert all(text.startswith("query: ") for batch in tokenizer.batches for text in batch)


def test_texts_are_run_in_batches_of_like_length(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(model, "_BATCH", 2)
    tokenizer = Tokenizer()
    seen: list[float] = []
    MeaningModel(Session(), tokenizer).vectors(["long text here", "a", "bb", "medium one"], progress=seen.append)
    assert tokenizer.batches == [["query: a", "query: bb"], ["query: medium one", "query: long text here"]]
    assert seen == [0.5, 1.0]


def test_cancel_stops_between_batches() -> None:
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(ProcessCancelledError):
        MeaningModel(Session(), Tokenizer()).vectors(["a"], cancel)


@pytest.fixture(autouse=True)
def path_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "path", list(sys.path))


def test_load_says_why_the_bundle_does_not_open(tmp_path: Path) -> None:
    with pytest.raises(MeaningError, match=r"model_quantized\.onnx is missing"):
        load(tmp_path)
    (tmp_path / "model_quantized.onnx").write_bytes(b"model")
    (tmp_path / "tokenizer.json").write_text("{}", encoding="utf-8")

    def missing(name: str) -> Any:
        raise ImportError(f"No module named '{name}'")

    with pytest.raises(MeaningError, match="onnxruntime does not load"):
        load(tmp_path, missing)

    def unreadable(path: str) -> Any:
        raise ValueError("not a tokenizer")

    def libraries(name: str) -> Any:
        where = str(tmp_path / name / "__init__.py")
        if name == "tokenizers":
            return SimpleNamespace(__file__=where, Tokenizer=SimpleNamespace(from_file=unreadable))
        return SimpleNamespace(__file__=where)

    with pytest.raises(MeaningError, match="the tokenizer does not open"):
        load(tmp_path, libraries)
