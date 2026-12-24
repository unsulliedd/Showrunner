"""The record of the subtitles the app wrote beside the videos, so its own files are still told from the user's once the
kept results they were made from are gone.

An entry speaks for its file only while the file's stamp is the one it was written with; a file changed since is the
user's. Whatever goes wrong with the record itself leaves a file without an entry, which is never replaced.
"""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Iterable
from dataclasses import asdict, dataclass, replace
from pathlib import Path

from showrunner.app.jobs.hashing import FileStamp, stamp
from showrunner.app.storage.files import write_json_atomic

_log = logging.getLogger(__name__)

FORMAT_VERSION = 1


@dataclass(frozen=True, slots=True)
class Written:
    path: str  # as named on disk: the case-folded key of a name such as "İ" opens no file
    stamp: FileStamp
    made: str  # the kept result it was written from, relative to the results folder
    again: bool = False  # to be made and written again, though nothing changed


class WrittenRecord:
    """One per file (`record_at`): a job adds entries while the planner reads them, so every access holds the lock."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._lock = threading.Lock()
        self._entries: dict[str, Written] | None = None  # None until first asked for
        self._saves = True

    def get(self, path: Path) -> Written | None:
        """The entry of `path`, whether or not the file is still as it was written."""
        with self._lock:
            return self._loaded().get(_key(path))

    def own(self, path: Path) -> Written | None:
        """The entry of `path` where the file is still as the app wrote it; the file is read only where its size and
        modification time say so already."""
        entry = self.get(path)
        try:
            return entry if entry is not None and _same_stat(entry) and stamp(path) == entry.stamp else None
        except OSError:
            return None

    def add(self, path: Path, written: FileStamp, made: str) -> None:
        """Enter or replace the entry of `path`, without a mark."""
        with self._lock:
            self._loaded()[_key(path)] = Written(str(path), written, made)
            self._save()

    def mark_again(self, paths: Iterable[Path]) -> None:
        """Mark the files to be made and written again; one with no entry is left out."""
        with self._lock:
            entries = self._loaded()
            for key in {_key(path) for path in paths} & entries.keys():
                entries[key] = replace(entries[key], again=True)
            self._save()

    def unmark(self, path: Path) -> None:
        """Take the mark off a file whose work was done and gave nothing to write."""
        with self._lock:
            entries, key = self._loaded(), _key(path)
            if key in entries and entries[key].again:
                entries[key] = replace(entries[key], again=False)
                self._save()

    def prune(self) -> None:
        """Drop the entries of files gone or changed since, by size and modification time alone. Those on a drive that
        is not there now are kept."""
        with self._lock:
            held = dict(self._loaded())
        # Looked up without the lock, so the planner does not wait for a slow drive.
        there = {anchor: Path(anchor).exists() for anchor in {Path(e.path).anchor for e in held.values()}}
        stale = [key for key, e in held.items() if there[Path(e.path).anchor] and not _still_there(e)]
        if not stale:
            return
        with self._lock:
            entries = self._loaded()
            for key in stale:
                if entries.get(key) is held[key]:  # not written again meanwhile
                    del entries[key]
            self._save()

    def _loaded(self) -> dict[str, Written]:
        if self._entries is None:
            self._entries = self._load()
        return self._entries

    def _load(self) -> dict[str, Written]:
        if not self._path.is_file():
            return {}
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
        except OSError:
            self._saves = False  # it may be whole, only held by another program: not written over
            _log.warning("The record of written subtitles %s cannot be read", self._path)
            return {}
        except ValueError:
            data = None
        files = data.get("files") if isinstance(data, dict) else None
        version = data.get("format") if isinstance(data, dict) else None
        if isinstance(version, int) and version > FORMAT_VERSION:
            self._saves = False  # left for the newer version that wrote it
            _log.warning("The record of written subtitles %s is of a newer version", self._path)
            return {}
        if version != FORMAT_VERSION or not isinstance(files, dict):
            _log.warning("The record of written subtitles %s is damaged and starts again", self._path)
            return {}
        entries = {}
        for raw in files.values():
            try:
                path = Path(raw["path"])
                entries[_key(path)] = Written(
                    str(path), FileStamp(**raw["stamp"]), str(raw["made"]), raw["again"] is True
                )
            except (KeyError, TypeError):
                _log.warning("An entry of the record of written subtitles is damaged and left out")
        return entries

    def _save(self) -> None:
        """A failure is logged and not raised: the subtitle is written already, and the next change saves all again."""
        if not self._saves or self._entries is None:
            return
        files = {key: asdict(entry) for key, entry in self._entries.items()}
        try:
            write_json_atomic(self._path, {"format": FORMAT_VERSION, "files": files})
        except (OSError, ValueError):  # ValueError: a file name that is no valid text
            _log.exception("Could not save the record of written subtitles")


_records: dict[Path, WrittenRecord] = {}
_records_lock = threading.Lock()


def record_at(path: Path) -> WrittenRecord:
    """The one record of the file at `path`: result stores are made anew in many places, and two records of one file
    would each write over the other's entries."""
    with _records_lock:
        return _records.setdefault(path, WrittenRecord(path))


def _key(path: Path) -> str:
    return str(path).casefold()


def _same_stat(entry: Written) -> bool:
    """Raises OSError where the file cannot be asked."""
    status = Path(entry.path).stat()
    return (status.st_size, status.st_mtime_ns) == (entry.stamp.size, entry.stamp.mtime_ns)


def _still_there(entry: Written) -> bool:
    try:
        return _same_stat(entry)
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError:  # no answer is not a change
        return True
