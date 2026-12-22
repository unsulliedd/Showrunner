"""Which llama.cpp model is chosen, whether the app's own models are there, and downloading one.

One setting holds the choice: `llama_model_file`, the path of an app model in the models folder or of the user's own
file; empty means the first app model. Only the app's own files are ever downloaded or written; the user's are only
read by the server.
"""

from __future__ import annotations

import shutil
import threading
from pathlib import Path

from showrunner.app.storage.paths import models_dir
from showrunner.tools.ai.models import APP_MODELS, AppModel
from showrunner.tools.dependencies.http import Http, UrllibHttp
from showrunner.tools.dependencies.install import Asset, Progress, download_file, part_size


def model_path(model: AppModel) -> Path:
    return models_dir() / model.file.name


def chosen_path(setting: str) -> Path:
    """The model file the server is started with: the one in the setting, else the first app model's place."""
    return Path(setting) if setting else model_path(APP_MODELS[0])


def app_model(path: Path) -> AppModel | None:
    """The app model `path` is the place of, whether downloaded or not; None for a file of the user's own."""
    try:
        folder = path.parent.resolve()
    except OSError:
        return None
    if folder != models_dir().resolve():
        return None
    return next((model for model in APP_MODELS if model.file.name.casefold() == path.name.casefold()), None)


def missing(setting: str) -> AppModel | None:
    """The chosen app model where its file is not downloaded yet; None where it is there, or the file is the user's."""
    path = chosen_path(setting)
    model = app_model(path)
    return model if model is not None and not path.is_file() else None


def still_needed(model: AppModel) -> int:
    """The bytes a download of `model` still has to bring, after the part an earlier one kept."""
    return model.file.size - part_size(model_path(model))


def free_space() -> int:
    """Free bytes on the drive of the models folder (or of the nearest folder above it that exists)."""
    folder = models_dir()
    while not folder.exists() and folder != folder.parent:
        folder = folder.parent
    return shutil.disk_usage(folder).free


def download(
    model: AppModel,
    progress: Progress,
    cancel: threading.Event,
    pause: threading.Event,
    http: Http | None = None,
) -> Path:
    """Download `model` into the models folder, going on from a kept part, checked by its size and SHA-256."""
    pinned = model.file
    asset = Asset(pinned.url, pinned.name, pinned.size, pinned.sha256)
    return download_file(asset, model_path(model), http or UrllibHttp(), progress, cancel, pause)
