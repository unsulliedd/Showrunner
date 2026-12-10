"""The meaning model: multilingual-e5-small, a sentence model that turns a line of any of about a hundred languages into
a vector, so lines that say the same thing lie close together, whatever their language. It runs on onnxruntime, and
its tokenizer on the `tokenizers` library; all three come as one bundle the app installs into its tools folder.

Opening the model and its tokenizer costs about half a second and 400 MB, so it is done only by a job that needs it,
and dropped with it; the dependency check only imports the two libraries.
"""

from __future__ import annotations

import importlib
import os
import threading
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from showrunner.tools.bundled import ONNXRUNTIME, ONNXRUNTIME_VERSION, BundledError, import_from
from showrunner.tools.process import ProcessCancelledError

if TYPE_CHECKING:
    import numpy as np

MODEL = "model_quantized.onnx"
TOKENIZER = "tokenizer.json"
TOKENIZERS = "tokenizers"
TOKENIZERS_VERSION = "0.23.3"
# The model's own convention for comparing texts with each other, as against a question with its answers.
_PREFIX = "query: "
_LONGEST = 512  # tokens the model reads of a text
_PAD = 1  # the tokenizer's padding token
_BATCH = 32
# Measured on an episode's 2,310 texts: 4.7 s on two threads, 3.1 s on four, 2.2 s on eight, 2.9 s on twelve.
THREADS = min(8, os.cpu_count() or 1)

# The languages the model was trained on, as ISO 639-1 codes (the model card's list).
_CODES = (
    "af am ar as az be bg bn br bs ca cs cy da de el en eo es et eu fa fi fr fy ga gd gl gu ha he hi hr hu hy id is "
    "it ja jv ka kk km kn ko ku ky la lo lt lv mg mk ml mn mr ms my ne nl no om or pa pl ps pt ro ru sa sd si sk sl so "
    "sq sr su sv sw ta te th tl tr ug uk ur uz vi xh yi zh"
)
LANGUAGES = frozenset(_CODES.split())


class MeaningError(Exception):
    """The bundle could not be imported or opened."""


class Session(Protocol):
    """What the model needs of an onnxruntime session; tests pass their own."""

    def run(self, output_names: None, input_feed: dict[str, Any], /) -> Sequence[Any]: ...


class Encoding(Protocol):
    @property
    def ids(self) -> list[int]: ...


class Tokenizer(Protocol):
    def encode_batch(self, texts: list[str], /) -> list[Encoding]: ...


class MeaningModel:
    """An opened model: `vectors` gives each text its normalised sentence vector."""

    def __init__(self, session: Session, tokenizer: Tokenizer) -> None:
        self._session = session
        self._tokenizer = tokenizer

    def vectors(
        self,
        texts: Sequence[str],
        cancel: threading.Event | None = None,
        progress: Callable[[float], None] | None = None,
    ) -> np.ndarray:
        """One row a text, in the order given, each of length 1. Texts of like length are run together, so little
        padding is computed; Cancel is checked between batches."""
        import numpy as np

        order = sorted(range(len(texts)), key=lambda index: len(texts[index]))
        found = np.zeros((len(texts), 0), np.float32)
        for first in range(0, len(order), _BATCH):
            if cancel is not None and cancel.is_set():
                raise ProcessCancelledError("cancelled", ["meaning"])
            batch = order[first : first + _BATCH]
            encoded = [e.ids[:_LONGEST] for e in self._tokenizer.encode_batch([_PREFIX + texts[i] for i in batch])]
            width = max(len(ids) for ids in encoded)
            ids = np.full((len(batch), width), _PAD, np.int64)
            mask = np.zeros((len(batch), width), np.int64)
            for row, tokens in enumerate(encoded):
                ids[row, : len(tokens)] = tokens
                mask[row, : len(tokens)] = 1
            feed = {"input_ids": ids, "attention_mask": mask, "token_type_ids": np.zeros_like(ids)}
            hidden = np.asarray(self._session.run(None, feed)[0], np.float32)
            pooled = (hidden * mask[..., None]).sum(1) / mask.sum(1, keepdims=True)
            pooled /= np.maximum(np.linalg.norm(pooled, axis=1, keepdims=True), 1e-12)
            if found.shape[1] == 0:
                found = np.zeros((len(texts), pooled.shape[1]), np.float32)
            found[batch] = pooled
            if progress is not None:
                progress(min(first + _BATCH, len(order)) / len(order))
        return found


def libraries(folder: Path, importer: Callable[[str], Any] = importlib.import_module) -> tuple[Any, Any]:
    """onnxruntime and tokenizers, imported from the bundle in `folder` (onnxruntime perhaps from another bundle that
    loaded it first). Raises `MeaningError` with the reason where either does not load."""
    try:
        runtime = import_from(ONNXRUNTIME, folder, ONNXRUNTIME_VERSION, importer)
        tokenizers = import_from(TOKENIZERS, folder, TOKENIZERS_VERSION, importer)
    except BundledError as error:
        raise MeaningError(str(error)) from error
    return runtime, tokenizers


def load(folder: Path, importer: Callable[[str], Any] = importlib.import_module) -> MeaningModel:
    """The model and tokenizer of the bundle in `folder`, opened. Raises `MeaningError` with the reason where they
    cannot be."""
    for name in (MODEL, TOKENIZER):
        if not (folder / name).is_file():
            raise MeaningError(f"{name} is missing")
    runtime, tokenizers = libraries(folder, importer)
    try:
        tokenizer = tokenizers.Tokenizer.from_file(str(folder / TOKENIZER))
    except Exception as error:
        raise MeaningError(f"the tokenizer does not open: {error}") from error
    try:
        options = runtime.SessionOptions()
        options.intra_op_num_threads = THREADS
        options.inter_op_num_threads = 1
        session = runtime.InferenceSession(str(folder / MODEL), options, providers=["CPUExecutionProvider"])
    except Exception as error:
        raise MeaningError(f"the model does not open: {error}") from error
    return MeaningModel(session, tokenizer)
