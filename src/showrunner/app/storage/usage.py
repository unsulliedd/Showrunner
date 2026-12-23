"""What the app keeps on disk, measured and cleared one kind at a time.

Clearing deletes what a kind names and nothing else: the app's own working files, which are made again when needed. A
link or a junction is removed as itself and never followed, and a cleared folder reached through a link is left as it
is. A file in use is skipped and counted.
"""

from __future__ import annotations

import logging
import os
import stat
import tempfile
import time
from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from showrunner.app.ai import models as app_models
from showrunner.app.jobs.store import JobStore
from showrunner.app.storage.files import TEMP_NAME
from showrunner.app.storage.paths import (
    data_dir,
    models_dir,
    profiles_dir,
    read_cache_path,
    results_dir,
    rules_dir,
    tools_dir,
)
from showrunner.tools.ai.models import APP_MODELS, AppModel
from showrunner.tools.dependencies.install import INSTALLERS, PART_SUFFIX, STAGING_PREFIX
from showrunner.tools.process import TEMP_PREFIX

_log = logging.getLogger(__name__)

# A temporary file written or touched since may belong to a run still going, here or in another window.
STARTED = time.time()


class Kind(StrEnum):
    RESULTS = "results"
    INSTALLERS = "installers"
    LEFTOVERS = "leftovers"
    CACHE = "cache"
    JOBS = "jobs"


@dataclass(frozen=True, slots=True)
class Usage:
    sizes: dict[Kind, int]
    models: dict[str, int]  # by model id, only those with a file or a kept part
    total: int  # of the whole data folder


@dataclass(slots=True)
class Cleared:
    freed: int = 0
    in_use: int = 0  # files that could not be deleted


def measure(store: JobStore) -> Usage:
    sizes = {kind: sum(map(_size, _targets(kind))) for kind in Kind if kind is not Kind.JOBS}
    sizes[Kind.JOBS] = store.ended_size()
    models = {model.id: sum(map(_size, files)) for model in APP_MODELS if (files := _model_files(model))}
    return Usage(sizes, models, sum(map(_size, _entries(data_dir()))))


def clear(kind: Kind, store: JobStore) -> Cleared:
    if kind is Kind.JOBS:
        return Cleared(freed=store.clear_finished())
    return _delete_all(_targets(kind))


def remove_model(model: AppModel) -> Cleared:
    """Delete the model the app downloaded and the part a broken download kept."""
    return _delete_all(_model_files(model))


def _targets(kind: Kind) -> list[Path]:
    """What clearing `kind` deletes."""
    if kind is Kind.RESULTS:
        return _inside(results_dir())
    if kind is Kind.INSTALLERS:
        return _inside(tools_dir() / INSTALLERS)
    if kind is Kind.CACHE:
        return [path] if os.path.lexists(path := read_cache_path()) else []
    assert kind is Kind.LEFTOVERS
    return _leftovers()


def _inside(folder: Path) -> list[Path]:
    """The entries of a folder of the app's; none where the folder is reached through a link."""
    return _entries(folder) if _own(folder) else []


def _own(folder: Path) -> bool:
    """Whether `folder`, inside the data folder, is reached through real folders only. The data folder itself may be
    a link: the user put it there."""
    base = data_dir()
    for part in (folder, *folder.parents):
        if part == base:
            return True
        if _is_link(part):
            return False
    return False


def _model_files(model: AppModel) -> list[Path]:
    if not _own(models_dir()):
        return []
    target = app_models.model_path(model)
    files = (target, target.with_name(target.name + PART_SUFFIX))
    return [path for path in files if os.path.lexists(path) and (_is_link(path) or not path.is_dir())]


def _leftovers() -> list[Path]:
    tools = tools_dir()
    found = [path for path in _inside(tools) if path.name.startswith(STAGING_PREFIX)]
    home = data_dir().resolve()
    found += [
        path
        for path in _entries(Path(tempfile.gettempdir()))
        # Never the data folder or one that holds it, whatever it is named.
        if path.name.startswith(TEMP_PREFIX) and not home.is_relative_to(path.resolve())
    ]
    folders = [data_dir(), *(f for f in (profiles_dir(), rules_dir()) if _own(f))]
    folders += [path for path in _inside(results_dir()) if not _is_link(path) and path.is_dir()]
    found += [
        path
        for folder in folders
        for path in _entries(folder)
        if TEMP_NAME.fullmatch(path.name) and not _is_link(path) and path.is_file()
    ]
    return [path for path in found if _touched(path) < STARTED]


def _is_link(path: Path) -> bool:
    return os.path.islink(path) or os.path.isjunction(path)


def _entries(folder: Path) -> list[Path]:
    try:
        return list(folder.iterdir())
    except OSError:
        return []


def _walk(path: Path) -> Iterable[os.stat_result]:
    """`path` and everything inside it, links as themselves."""
    try:
        status = path.lstat()
    except OSError:
        return
    yield status
    if stat.S_ISDIR(status.st_mode) and not _is_link(path):
        for child in _entries(path):
            yield from _walk(child)


def _size(path: Path) -> int:
    """The bytes of the files at `path`; a link counts nothing, as clearing frees nothing behind it."""
    return sum(status.st_size for status in _walk(path) if stat.S_ISREG(status.st_mode))


def _touched(path: Path) -> float:
    """When anything at `path` was last written."""
    return max((status.st_mtime for status in _walk(path)), default=float("inf"))


def _delete_all(paths: Iterable[Path]) -> Cleared:
    cleared = Cleared()
    for path in paths:
        _delete(path, cleared)
    return cleared


def _delete(path: Path, cleared: Cleared) -> None:
    try:
        if _is_link(path):
            try:
                os.unlink(path)
            except OSError:
                os.rmdir(path)  # removes a junction or a folder link itself, never what it points to
        elif path.is_dir():
            for child in list(path.iterdir()):
                _delete(child, cleared)
            if not any(path.iterdir()):  # else what stayed inside is counted already
                path.rmdir()
        else:
            size = path.lstat().st_size
            path.unlink()
            cleared.freed += size
    except FileNotFoundError:
        pass  # gone meanwhile
    except OSError as error:
        _log.warning("Could not delete %s: %s", path, error)
        cleared.in_use += 1
