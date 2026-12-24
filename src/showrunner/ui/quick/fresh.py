"""Work again from scratch on the open place: the question in its states, and the notice once it is done.

What is kept is found on a pool thread while the question shows, so Cancel or Escape meanwhile changes nothing. The
results go on a pool thread too, and no job starts while they do (`Run.hold`).
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from functools import partial
from typing import Any

from PySide6.QtCore import Property, QObject, Signal, Slot

from showrunner.app.batches.batch import BatchKind
from showrunner.app.jobs.fresh import Forgotten, Found, find, forget
from showrunner.app.jobs.stages import Stage
from showrunner.app.library.loader import BackgroundJob
from showrunner.core.media import MediaItem
from showrunner.ui.i18n.catalog import tr, tr_plural
from showrunner.ui.quick.run import Run
from showrunner.ui.quick.storage import size
from showrunner.ui.quick.tracks import item_title
from showrunner.ui.quick.workspace import Workspace

_log = logging.getLogger(__name__)


class Fresh(QObject):
    """`app.fresh`."""

    changed = Signal()
    asked = Signal()  # the window opens the question
    _looked = Signal(int, float)  # from the pool thread: how far a look is

    def __init__(
        self, workspace: Workspace, run: Run, results_gone: Callable[[], None], parent: QObject | None = None
    ) -> None:
        super().__init__(parent)
        self._workspace = workspace
        self._run = run
        self._results_gone = results_gone
        self._question: dict[str, Any] = {}
        self._notice: dict[str, str] = {}
        # What the question is about, as the place was when it was asked.
        self._place = ""
        self._items: tuple[MediaItem, ...] = ()
        self._stages: tuple[Stage, ...] = ()
        self._found: Found | None = None
        self._look = 0  # the newest look; an older one's answer is dropped
        self._cancel = threading.Event()
        self._looked.connect(self._on_looked)
        workspace.place_left.connect(self._forget_notice)
        run.jobs.started.connect(self._forget_notice)

    # What QML reads

    @Property("QVariantMap", notify=changed)
    def question(self) -> dict[str, Any]:
        """`title`, `text`, `yes`, `no`, and `ready` where it can be answered with yes; `warn` for a text that says
        why not; `progress` (0 to 1) while what is kept is looked for. Empty when nothing is asked."""
        return self._question

    @Property("QVariantMap", notify=changed)
    def notice(self) -> dict[str, str]:
        """What the last one did, until another place opens or a job starts; empty before one."""
        return self._notice

    @property
    def available(self) -> bool:
        """The programs and the rules are known, without which the plans name other results, and nothing is being
        dropped."""
        workspace = self._workspace
        ready = workspace.statuses is not None and workspace.rules_known
        return workspace.key is not None and ready and not self._run.jobs.clearing

    # Actions

    def ask(self) -> None:
        workspace = self._workspace
        key = workspace.key
        if key is None or not self.available:
            return
        self.stop()
        batch = workspace.batch
        self._notice, self._found, self._place = {}, None, batch["title"]
        self._items = tuple(workspace.items)
        self._stages = workspace.stages(workspace.statuses or {})
        title = (
            tr("fresh.heading", place=self._place)
            if key.kind in (BatchKind.SHOW, BatchKind.MOVIES, BatchKind.MOVIE)
            else tr("fresh.heading_in", place=self._place, over=batch["over"])
        )
        self._question = {"title": title, "yes": tr("fresh.yes"), "no": tr("common.cancel"), "ready": False}
        if held := self._held():
            self._say(text=held, warn=True)
        else:
            self._say(text=tr_plural("fresh.finding", len(self._items)), progress=0.0)
            self._start_look()
        self.asked.emit()

    @Slot(bool)
    def answer(self, yes: bool) -> None:
        """The answer to the question. Whether a file is held is asked again: it may have been queued meanwhile."""
        found, question = self._found, self._question
        self.stop()
        if not yes or found is None or not self.available:
            return
        if held := self._held():
            self._question = question
            self._say(text=held, warn=True, ready=False)
            self.asked.emit()
            return
        self._run.hold(True)
        job = BackgroundJob(partial(forget, self._stages, found))
        job.finished.connect(self._on_forgotten)
        job.failed.connect(self._on_failed)
        job.start()

    def stop(self) -> None:
        """Take the question away; a look still running ends, and its answer is dropped."""
        self._cancel.set()
        self._look += 1
        self._found = None
        self._question = {}
        self.changed.emit()

    # Inside

    def _start_look(self) -> None:
        workspace, items = self._workspace, self._items
        assert workspace.key is not None
        inside = {item.file.path for item in items}
        others = [item for item in workspace.model.library.items if item.file.path not in inside]
        profiles = workspace.batches.file_profiles(items, workspace.key)
        self._cancel = threading.Event()
        look = self._look
        report = partial(self._looked.emit, look)
        job = BackgroundJob(partial(find, items, profiles, self._stages, others, self._cancel, report))
        job.finished.connect(partial(self._on_found, look))
        job.failed.connect(partial(self._on_look_failed, look))
        job.start()

    def _held(self) -> str:
        """Why the place has to wait: a file of it is in the queue, or being written or read again."""
        paths = [item.file.path for item in self._items]
        names = {item.file.path: item_title(item) for item in self._items}
        if (path := self._run.queue.holding(paths)) is not None:
            return tr("fresh.held", file=names[path])
        locked = self._run.locked_paths()
        path = next((path for path in paths if path in locked), None)
        return tr("fresh.held_job", file=names[path]) if path is not None else ""

    def _say(self, **said: Any) -> None:
        self._question = {**self._question, **said}
        self.changed.emit()

    def _on_looked(self, look: int, fraction: float) -> None:
        if look == self._look and self._found is None:
            self._say(progress=fraction)

    def _on_found(self, look: int, found: Found) -> None:
        if look != self._look:
            return
        self._found = found
        del self._question["progress"]
        if not found.anything:
            title = tr("fresh.nothing", place=self._place)
            self._say(title=title, text=tr("fresh.nothing.text"), yes="", no=tr("common.close"))
            return
        parts = []
        if found.folders:
            files = tr_plural("fresh.files", found.files)
            parts.append(tr("fresh.forgets", files=files, size=size(found.size)))
        written = [tr_plural("fresh.written", len(found.written))] if found.written else []
        parts += [" ".join([*written, tr("fresh.hearing")]), tr("fresh.stays")]
        self._say(text="\n\n".join(parts), ready=True)

    def _on_look_failed(self, look: int, error: Exception) -> None:
        _log.error("Looking for what is kept failed: %s", error)
        if look == self._look:
            del self._question["progress"]
            self._say(text=tr("fresh.failed_look", error=error), warn=True)

    def _on_forgotten(self, done: Forgotten) -> None:
        parts = [tr("fresh.done.dropped", size=size(done.freed))] if done.freed else []
        if done.marked:
            parts.append(tr_plural("fresh.done.written", done.marked))
        text = tr("fresh.done", place=self._place, what=tr("fresh.done.joined").join(parts))
        if done.in_use:
            in_use = tr_plural("fresh.in_use", done.in_use)
            text = f"{text} {in_use}" if parts else in_use
        self._notice = {"text": text, "tone": "change" if done.in_use else "add"}
        self._end()

    def _on_failed(self, error: Exception) -> None:
        _log.error("Working again from scratch failed: %s", error)
        self._notice = {"text": tr("fresh.failed", error=error), "tone": "drop"}
        self._end()

    def _end(self) -> None:
        self.changed.emit()
        try:
            self._results_gone()
        finally:
            self._run.hold(False)

    def _forget_notice(self) -> None:
        if self._notice:
            self._notice = {}
            self.changed.emit()
