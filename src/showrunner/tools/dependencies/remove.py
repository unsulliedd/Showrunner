"""Removing a program's folder from the app's tools folder: held aside, then to the Recycle Bin, or left for the next
start where the app itself has its files open.

A removal first moves `<tools>/<id>` into a holding folder beside it, `<tools>/.removing-<id>/<id>`, in one rename. On
Windows a folder with an open file inside cannot be renamed, so that rename is also the test of whether the program is
in use: where it fails, nothing has moved and the id goes on the `.remove` list for the next start. Once held, nothing
can start the program any more (no copy is at its place), and the held folder keeps its own name in the Recycle Bin.
Whatever stays in a holding folder (a crash, a power cut, a removal that was cancelled late) goes back to its place at
the next start, unless the id is still on the list.

The list is a file anyone can write, so nothing in it is trusted: only known ids count, and the folder acted on is
always a direct child of the tools folder that is a real folder, never a link or a junction.
"""

from __future__ import annotations

import contextlib
import logging
import os
import shutil
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from pathlib import Path

from showrunner.tools.recycle import size_of

_log = logging.getLogger(__name__)

# The ids whose folders go at the next start, one per line.
REMOVE_LIST = ".remove"
# The holding folder of one program; a dot first, so it is never taken for a program, and not `.install-`, so it is
# never taken for an install's staging.
HOLDER_PREFIX = ".removing-"

type Recycle = Callable[[Sequence[Path]], None]


@dataclass(frozen=True, slots=True)
class Refused:
    """A removal the Recycle Bin did not take at the start: the folder stays held, its id stays on the list."""

    reason: str
    size: int


def _real_folder(path: Path) -> bool:
    return path.is_dir() and not path.is_symlink() and not path.is_junction()


def own_folder(tools_dir: Path, spec_id: str) -> Path | None:
    """`<tools>/<id>` where it is a real folder of its own."""
    folder = tools_dir / spec_id
    return folder if _real_folder(folder) else None


def holder(tools_dir: Path, spec_id: str) -> Path:
    return tools_dir / f"{HOLDER_PREFIX}{spec_id}"


def held(tools_dir: Path, spec_id: str) -> Path | None:
    """The program's folder where a removal holds it aside."""
    box = holder(tools_dir, spec_id)
    folder = box / spec_id
    return folder if _real_folder(box) and _real_folder(folder) else None


def pending(tools_dir: Path, known: Collection[str]) -> list[str]:
    """The ids on the list, in order, without repeats; anything that is not a known id is left out. A list that cannot
    be read counts as empty."""
    try:
        text = (tools_dir / REMOVE_LIST).read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as error:
        _log.warning("The list of programs to remove cannot be read: %s", error)
        return []
    return list(dict.fromkeys(line.strip() for line in text.splitlines() if line.strip() in known))


def _write(tools_dir: Path, ids: Sequence[str]) -> None:
    path = tools_dir / REMOVE_LIST
    if not ids:
        path.unlink(missing_ok=True)
        return
    tools_dir.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(f"{spec_id}\n" for spec_id in ids), encoding="utf-8")


def add_pending(tools_dir: Path, spec_id: str, known: Collection[str]) -> None:
    ids = pending(tools_dir, known)
    if spec_id not in ids:
        _write(tools_dir, [*ids, spec_id])


def drop_pending(tools_dir: Path, spec_id: str, known: Collection[str]) -> None:
    ids = pending(tools_dir, known)
    if spec_id in ids:
        _write(tools_dir, [i for i in ids if i != spec_id])


def waiting(tools_dir: Path) -> bool:
    """Whether the start has anything to do here: a list, or a holding folder."""
    return (tools_dir / REMOVE_LIST).exists() or any(tools_dir.glob(f"{HOLDER_PREFIX}*"))


def hold(tools_dir: Path, spec_id: str) -> Path | None:
    """Move the program's folder aside, in one rename; None where it cannot be renamed (in use) or is not a real
    folder, and then nothing has moved."""
    folder = own_folder(tools_dir, spec_id)
    if folder is None:
        return None
    box = holder(tools_dir, spec_id)
    try:
        box.mkdir(exist_ok=True)
        if not _real_folder(box) or (box / spec_id).exists():
            return None
        os.rename(folder, box / spec_id)
    except OSError as error:
        _log.info("%s cannot be moved now: %s", folder, error)
        _clear_holder(box)
        return None
    return box / spec_id


def put_back(tools_dir: Path, spec_id: str) -> bool:
    """The held folder back at its place, where that place is free; whether it went back."""
    folder = held(tools_dir, spec_id)
    if folder is None or (tools_dir / spec_id).exists():
        return False
    try:
        os.rename(folder, tools_dir / spec_id)
    except OSError as error:
        _log.warning("%s could not be put back: %s", folder, error)
        return False
    _clear_holder(holder(tools_dir, spec_id))
    return True


def recycle_held(tools_dir: Path, spec_id: str, recycle: Recycle) -> None:
    """The held folder to the Recycle Bin. Raises `RecycleError` (the folder still held) where it did not go."""
    folder = held(tools_dir, spec_id)
    if folder is None:
        return
    recycle([folder])
    _clear_holder(holder(tools_dir, spec_id))


def delete_held(tools_dir: Path, spec_id: str) -> None:
    """The held folder deleted for good, asked for first. Where that fails part way, what is left goes back to the
    program's place, so a download replaces it, and the error is raised."""
    folder = held(tools_dir, spec_id)
    if folder is None:
        return
    try:
        shutil.rmtree(folder)
    except OSError:
        put_back(tools_dir, spec_id)
        raise
    _clear_holder(holder(tools_dir, spec_id))


def size(tools_dir: Path, spec_id: str) -> int:
    """The size of the program's folder, at its place or held."""
    folder = own_folder(tools_dir, spec_id) or held(tools_dir, spec_id)
    return size_of(folder) if folder is not None else 0


def finish(tools_dir: Path, known: Collection[str], recycle: Recycle) -> dict[str, Refused]:
    """At the start, before the first check: every holding folder whose id is no longer on the list goes back to its
    place; every id on the list has its folder moved to the Recycle Bin. A folder still in use stays on the list; one
    the bin refuses stays held, and its reason is returned. Nothing is deleted for good here."""
    ids = pending(tools_dir, known)
    for box in sorted(tools_dir.glob(f"{HOLDER_PREFIX}*")):
        spec_id = box.name.removeprefix(HOLDER_PREFIX)
        if spec_id in known and spec_id not in ids:
            put_back(tools_dir, spec_id)
    refused: dict[str, Refused] = {}
    left: list[str] = []
    for spec_id in ids:
        folder = held(tools_dir, spec_id) or hold(tools_dir, spec_id)
        if folder is None:
            if own_folder(tools_dir, spec_id) is not None:
                left.append(spec_id)  # still in use: another copy of the app may be running
            continue
        try:
            recycle_held(tools_dir, spec_id, recycle)
        except OSError as error:  # the bin's refusal, or the shell's failure: asked about when Programs opens
            refused[spec_id] = Refused(str(error), size_of(folder) if folder.exists() else 0)
            left.append(spec_id)
    _write(tools_dir, left)
    return refused


def _clear_holder(box: Path) -> None:
    with contextlib.suppress(OSError):
        box.rmdir()  # only where it is empty
