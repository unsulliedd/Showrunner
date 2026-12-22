"""The llama.cpp model chosen: an empty setting means the first app model, an app model's place is known by its folder
and name, a file of the user's own is never taken for one, and a download goes into the models folder."""

from __future__ import annotations

import contextlib
import hashlib
import io
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest

from showrunner.app.ai import models
from showrunner.app.storage.paths import HOME_ENV_VAR, models_dir
from showrunner.tools.ai.models import APP_MODELS, QWEN_4B, QWEN_9B, AppModel
from showrunner.tools.dependencies.install import PART_SUFFIX
from showrunner.tools.dependencies.specs import PinnedFile

DATA = b"GGUF" + bytes(2000)
SMALL = AppModel(
    "qwen3_5_9b",
    PinnedFile(
        "https://huggingface.co/owner/model/resolve/0123/small.gguf",
        "small.gguf",
        len(DATA),
        hashlib.sha256(DATA).hexdigest(),
    ),
)


@pytest.fixture(autouse=True)
def data_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv(HOME_ENV_VAR, str(tmp_path))
    return tmp_path


def test_the_two_models_are_pinned_to_a_commit_with_size_and_digest() -> None:
    assert [m.id for m in APP_MODELS] == ["qwen3_5_9b", "qwen3_5_4b"]
    for model in APP_MODELS:
        assert model.file.url.startswith("https://huggingface.co/bartowski/")
        assert "/resolve/" in model.file.url
        assert model.file.url.endswith(model.file.name)
        assert len(model.file.sha256) == 64
    assert (QWEN_9B.file.size, QWEN_4B.file.size) == (6_169_341_984, 3_013_027_808)


def test_an_empty_setting_means_the_first_app_model_not_downloaded_yet() -> None:
    assert models.chosen_path("") == models_dir() / QWEN_9B.file.name
    assert models.missing("") is QWEN_9B
    assert models.still_needed(QWEN_9B) == QWEN_9B.file.size


def test_an_app_model_is_known_by_its_folder_and_a_file_of_ones_own_is_kept_as_it_is(tmp_path: Path) -> None:
    four = models.model_path(QWEN_4B)
    assert models.app_model(four) is QWEN_4B
    assert models.missing(str(four)) is QWEN_4B
    four.parent.mkdir(parents=True)
    four.write_bytes(b"GGUF")
    assert models.missing(str(four)) is None
    # A file of the same name elsewhere is the user's: never downloaded, never said to be missing.
    own = tmp_path / "elsewhere" / QWEN_9B.file.name
    assert models.app_model(own) is None
    assert models.missing(str(own)) is None
    assert models.chosen_path(str(own)) == own


def test_a_kept_part_counts_against_what_is_still_needed() -> None:
    path = models.model_path(QWEN_9B)
    path.parent.mkdir(parents=True)
    path.with_name(path.name + PART_SUFFIX).write_bytes(bytes(1000))
    assert models.still_needed(QWEN_9B) == QWEN_9B.file.size - 1000


def test_free_space_is_measured_where_the_folder_will_be() -> None:
    assert not models_dir().exists()
    assert models.free_space() > 0


class Http:
    def __init__(self) -> None:
        self.urls: list[str] = []

    def fetch(self, url: str, limit: int) -> bytes:
        raise NotImplementedError

    @contextlib.contextmanager
    def stream(self, url: str, start: int = 0) -> Iterator[object]:
        self.urls.append(url)

        class Response:
            status = 200
            length = len(DATA)

            def __init__(self) -> None:
                self.url = url
                self._data = io.BytesIO(DATA)

            def read(self, size: int = -1, /) -> bytes:
                return self._data.read(size)

        yield Response()


def test_a_download_lands_in_the_models_folder_under_its_name() -> None:
    http = Http()
    path = models.download(SMALL, lambda done, total: None, threading.Event(), threading.Event(), http)
    assert path == models_dir() / "small.gguf"
    assert path.read_bytes() == DATA
    assert http.urls == [SMALL.file.url]
