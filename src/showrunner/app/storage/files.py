"""Atomic file writing, and measuring and deleting the app's own files: a link or a junction is removed as itself and
never followed, and a file in use is skipped and counted."""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import stat
import tempfile
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_log = logging.getLogger(__name__)

# The name of the file `write_text_atomic` writes first: left behind only where a write was cut short.
TEMP_NAME = re.compile(r"\..+\.[a-z0-9_]{8}\.tmp")


def write_text_atomic(path: Path, text: str) -> None:
    """Write `text` as UTF-8 so that `path` holds either the old content or the new, never a partial file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    # The temporary file sits in the target folder: a replace across volumes is not atomic.
    fd, temp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_name, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temp_name)
        raise


def write_json_atomic(path: Path, data: Any) -> None:
    """Write `data` as JSON with the guarantee of `write_text_atomic`."""
    write_text_atomic(path, json.dumps(data, indent=2, ensure_ascii=False) + "\n")


@dataclass(slots=True)
class Cleared:
    freed: int = 0
    in_use: int = 0  # files that could not be deleted


def is_link(path: Path) -> bool:
    return os.path.islink(path) or os.path.isjunction(path)


def entries(folder: Path) -> list[Path]:
    try:
        return list(folder.iterdir())
    except OSError:
        return []


def walk(path: Path) -> Iterator[os.stat_result]:
    """`path` and everything inside it, links as themselves."""
    try:
        status = path.lstat()
    except OSError:
        return
    yield status
    if stat.S_ISDIR(status.st_mode) and not is_link(path):
        for child in entries(path):
            yield from walk(child)


def size_of(path: Path) -> int:
    """The bytes of the files at `path`; a link counts nothing, as clearing frees nothing behind it."""
    return sum(status.st_size for status in walk(path) if stat.S_ISREG(status.st_mode))


def delete_all(paths: Iterable[Path]) -> Cleared:
    cleared = Cleared()
    for path in paths:
        delete(path, cleared)
    return cleared


def delete(path: Path, cleared: Cleared) -> None:
    try:
        if is_link(path):
            try:
                os.unlink(path)
            except OSError:
                os.rmdir(path)  # removes a junction or a folder link itself, never what it points to
        elif path.is_dir():
            for child in list(path.iterdir()):
                delete(child, cleared)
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
