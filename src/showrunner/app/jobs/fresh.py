"""Work again from scratch: forget the kept results of a place's files and have the subtitles the app wrote beside them
made and written again by the next Apply.

Finding changes nothing. Then the subtitles are marked before the results go: a stop between the two leaves marks alone,
and the next Apply writes the same subtitles again from the results still kept. Nothing beside a video changes here.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from showrunner.app.jobs.hashing import FileStamp, stamp
from showrunner.app.jobs.queue import UNFINISHED, item_state
from showrunner.app.jobs.stages import Stage, SubtitlesStage
from showrunner.app.jobs.store import QueuedJob
from showrunner.app.profiles.profile import Profile
from showrunner.app.storage.files import size_of
from showrunner.core.media import MediaItem
from showrunner.stages.subtitles import FinishedSubtitle, SubtitlePlan

type _Written = tuple[SubtitlePlan, FinishedSubtitle, Path]


@dataclass(frozen=True, slots=True)
class Found:
    """What working again on a place forgets."""

    files: int = 0  # the files something is kept or written for
    size: int = 0
    folders: frozenset[Path] = frozenset()
    written: tuple[_Written, ...] = ()  # the app's own subtitles beside the videos, to be written again
    anything: bool = False  # False where the next Apply works from scratch already


@dataclass(frozen=True, slots=True)
class Forgotten:
    freed: int
    in_use: int  # files or folders another program held, left as they are
    marked: int


@dataclass(slots=True)
class _Claims:
    """Stands in for the marks: the plan writes every file again that can be, and the files it asked for are noted."""

    stage: SubtitlesStage
    claimed: dict[Path, _Written] = field(default_factory=dict)

    def __call__(self, plan: SubtitlePlan, finished: FinishedSubtitle, path: Path) -> bool:
        if not self.stage.results.redoes(plan, finished, path):
            return False
        self.claimed[path] = (plan, finished, path)
        return True


def holding(items: Sequence[QueuedJob], paths: Iterable[Path], running: int | None) -> Path | None:
    """The first of `paths` an unfinished queue item holds: a running one writes the results that would go, and one
    that waits keeps the plan it was made with."""
    held = {path for item in items if item_state(item, item.id == running) in UNFINISHED for path in item.paths}
    return next((path for path in paths if path in held), None)


def find(
    items: Sequence[MediaItem],
    profiles: Mapping[Path, Profile],
    stages: Sequence[Stage],
    others: Iterable[MediaItem],
    cancel: threading.Event,
    progress: Callable[[float], None] = lambda fraction: None,
) -> Found:
    """What is kept for `items`, by their plans and by the stamps of their files. `others` are the videos outside the
    place: a stamp one of their files shares names no result here, so nothing of theirs is taken. What a copy of the
    place's file keeps by the plans is still found, as those folders are named after the video's path."""
    stage = next(stage for stage in stages if isinstance(stage, SubtitlesStage))
    store, records = stage.results, stage.results.records()
    outside = _stats(others, cancel)
    files, folders, written, marked = 0, set[Path](), dict[Path, _Written](), 0
    for number, item in enumerate(items):
        if cancel.is_set():
            return Found()
        progress(number / len(items))
        profile, claims = profiles[item.file.path], _Claims(stage)
        again = stage.plan_again(item, profile, claims)
        asked = {f.target for f in again.finished if f.overwrites}  # not those that cannot be made now
        own = {path: claim for path, claim in claims.claimed.items() if path in asked}
        planned = stage.folders(again) | stage.folders(stage.plan_again(item, profile, lambda *_: False))
        stamps = {s for path in _files(item) if (s := _stamp(path)) and (s.size, s.mtime_ns) not in outside}
        kept = store.of_stamps(records, stamps, planned)
        files += bool(kept or own)
        folders |= kept
        written |= own
        marked += sum((entry := store.written.get(path)) is not None and entry.again for path in own)
    size = sum(size_of(folder) for folder in folders)
    return Found(files, size, frozenset(folders), tuple(written.values()), bool(folders) or marked < len(written))


def forget(stages: Sequence[Stage], found: Found) -> Forgotten:
    """Mark the subtitles, then drop the results. Each file is asked again whether it is still the app's own."""
    store = next(stage for stage in stages if isinstance(stage, SubtitlesStage)).results
    marked = sum(store.mark_again(*written) for written in found.written)
    cleared = store.drop(found.folders)
    return Forgotten(cleared.freed, cleared.in_use, marked)


def _files(item: MediaItem) -> list[Path]:
    return [item.file.path, *(subtitle.path for subtitle in item.subtitles)]


def _stamp(path: Path) -> FileStamp | None:
    try:
        return stamp(path)
    except OSError:
        return None  # gone, or on a drive that is not there: its plan still names its folders


def _stats(items: Iterable[MediaItem], cancel: threading.Event) -> set[tuple[int, int]]:
    """The size and modification time of every file of `items`: enough to see that a stamp may be shared."""
    found = set()
    for item in items:
        if cancel.is_set():
            break
        for path in _files(item):
            try:
                status = path.stat()
            except OSError:
                continue
            found.add((status.st_size, status.st_mtime_ns))
    return found
