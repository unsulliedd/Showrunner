from __future__ import annotations

import struct
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest

from showrunner.tools.process import ProcessCancelledError
from showrunner.tools.silero import vad
from showrunner.tools.silero.vad import SileroError, SileroVad, load


class FakeSession:
    """Scores each window by its last sample and counts the state on, so the tests see what each run was given."""

    def __init__(self) -> None:
        self.inputs: list[np.ndarray] = []
        self.states: list[float] = []

    def run(self, output_names: None, feed: dict[str, Any], /) -> tuple[np.ndarray, np.ndarray]:
        assert feed["sr"] == 16000
        assert feed["sr"].dtype == np.int64
        assert feed["state"].shape == (2, 1, 128)
        self.inputs.append(feed["input"])
        self.states.append(float(feed["state"][0, 0, 0]))
        return np.array([[feed["input"][0, -1]]], np.float32), feed["state"] + 1


def pcm(*values: int) -> bytes:
    return struct.pack(f"<{len(values)}h", *values)


def test_each_window_is_read_with_the_end_of_the_one_before_and_the_state_carried() -> None:
    session = FakeSession()
    samples = [0] * 511 + [16384] + [0] * 511 + [-16384] + [8192] * 10
    chances = SileroVad(session).probabilities(pcm(*samples))
    # Three windows, the last filled with silence.
    assert chances == [0.5, -0.5, 0.0]
    assert [window.shape for window in session.inputs] == [(1, 576)] * 3
    assert not session.inputs[0][0, :64].any()  # silence before the first window
    assert session.inputs[1][0, 63] == 0.5  # the end of the first window leads the second
    assert session.inputs[2][0, 64:74].tolist() == [0.25] * 10
    assert not session.inputs[2][0, 74:].any()
    assert session.states == [0.0, 1.0, 2.0]


def test_an_odd_byte_and_no_samples_are_read_as_nothing() -> None:
    assert SileroVad(FakeSession()).probabilities(b"") == []
    assert SileroVad(FakeSession()).probabilities(b"\x01") == []


def test_cancel_stops_between_windows() -> None:
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(ProcessCancelledError):
        SileroVad(FakeSession()).probabilities(pcm(*[0] * 1024), cancel)


@pytest.fixture(autouse=True)
def nothing_loaded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(vad, "_loaded", {})
    monkeypatch.setattr(sys, "path", list(sys.path))


def runtime_in(folder: Path, fail: str = "") -> Any:
    class Options:
        intra_op_num_threads = 0
        inter_op_num_threads = 0

    def session(path: str, options: Options, providers: list[str]) -> FakeSession:
        if fail == "session":
            raise RuntimeError("bad model")
        assert (options.intra_op_num_threads, options.inter_op_num_threads, providers) == (
            1,
            1,
            ["CPUExecutionProvider"],
        )
        return FakeSession()

    return SimpleNamespace(
        __file__=str(folder / "onnxruntime" / "__init__.py"), SessionOptions=Options, InferenceSession=session
    )


def test_load_opens_the_model_once_with_onnxruntime_from_the_bundle(tmp_path: Path) -> None:
    (tmp_path / "silero_vad.onnx").write_bytes(b"model")
    imports = []

    def importer(name: str) -> Any:
        imports.append(name)
        return runtime_in(tmp_path)

    found = load(tmp_path, importer)
    assert load(tmp_path, importer) is found
    assert imports == ["onnxruntime"]


def test_load_says_why_the_bundle_does_not_run(tmp_path: Path) -> None:
    with pytest.raises(SileroError, match=r"silero_vad.onnx is missing"):
        load(tmp_path)
    (tmp_path / "silero_vad.onnx").write_bytes(b"model")

    def missing(name: str) -> Any:
        raise ImportError("No module named 'onnxruntime'")

    with pytest.raises(SileroError, match="onnxruntime does not load"):
        load(tmp_path, missing)
    with pytest.raises(SileroError, match="another onnxruntime"):
        load(tmp_path, lambda name: runtime_in(tmp_path.parent / "elsewhere"))
    with pytest.raises(SileroError, match="the model does not open"):
        load(tmp_path, lambda name: runtime_in(tmp_path, "session"))
