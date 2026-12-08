"""Silero voice detection: a small neural model that tells voices from music and effects, run on onnxruntime.

Both come as one bundle the app installs into its tools folder. onnxruntime is a compiled library that imports itself
by its own name, so the bundle's folder is put on the module search path; the app never depends on it otherwise.
"""

from __future__ import annotations

import importlib
import sys
import threading
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, Protocol

from showrunner.tools.process import ProcessCancelledError

MODEL = "silero_vad.onnx"
RATE = 16000  # samples a second the model listens at, mono, 16-bit little-endian
WINDOW = 512  # samples the model scores at a time (32 ms)
_CONTEXT = 64  # samples of the window before, which the model reads with each window
_STATE = (2, 1, 128)

_lock = threading.Lock()
_loaded: dict[Path, SileroVad] = {}


class SileroError(Exception):
    """The bundle could not be loaded."""


class Session(Protocol):
    """What the detector needs of an onnxruntime session; tests pass their own."""

    def run(self, output_names: None, input_feed: dict[str, Any], /) -> Sequence[Any]: ...


class SileroVad:
    """A loaded model, scoring speech window by window."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def probabilities(self, pcm: bytes, cancel: threading.Event | None = None) -> list[float]:
        """The chance of speech in each `WINDOW` of `pcm` (16 kHz mono 16-bit samples), in order; a last part window
        is filled with silence. Each window is read with the end of the one before and the model's state carried, as
        the model is made to run."""
        import numpy as np

        samples = np.frombuffer(pcm[: len(pcm) - len(pcm) % 2], "<i2").astype(np.float32) / 32768
        count = -(-len(samples) // WINDOW)
        # Silence before the first window is its context; silence after the last fills it.
        padded = np.pad(samples, (_CONTEXT, count * WINDOW - len(samples)))
        state = np.zeros(_STATE, np.float32)
        rate = np.array(RATE, np.int64)
        found: list[float] = []
        for index in range(count):
            if cancel is not None and cancel.is_set():
                raise ProcessCancelledError("cancelled", ["silero"])
            start = index * WINDOW
            window = padded[start : start + _CONTEXT + WINDOW][np.newaxis, :]
            chance, state = self._session.run(None, {"input": window, "state": state, "sr": rate})
            found.append(float(chance[0, 0]))
        return found


def load(folder: Path, importer: Callable[[str], Any] = importlib.import_module) -> SileroVad:
    """The model of the bundle in `folder`, with onnxruntime imported from there; loaded once per process. Raises
    `SileroError` with the reason where it cannot run."""
    with _lock:
        if folder in _loaded:
            return _loaded[folder]
        if not (folder / MODEL).is_file():
            raise SileroError(f"{MODEL} is missing")
        if str(folder) not in sys.path:
            sys.path.insert(0, str(folder))
        try:
            runtime = importer("onnxruntime")
        except Exception as error:  # a broken native library raises more than ImportError
            raise SileroError(f"onnxruntime does not load: {error}") from error
        where = Path(getattr(runtime, "__file__", "") or "")
        if not where.is_relative_to(folder):
            raise SileroError(f"another onnxruntime is loaded, from {where.parent}")
        try:
            options = runtime.SessionOptions()
            options.intra_op_num_threads = 1
            options.inter_op_num_threads = 1
            session = runtime.InferenceSession(str(folder / MODEL), options, providers=["CPUExecutionProvider"])
        except Exception as error:
            raise SileroError(f"the model does not open: {error}") from error
        _loaded[folder] = found = SileroVad(session)
        return found
