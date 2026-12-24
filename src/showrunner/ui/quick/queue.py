"""The drawer's Queue tab: places added from the library's menu, each a stored job made when it was added, run one
after another through `Jobs`, which runs Apply's jobs too, so a queue item is written, checked and its original kept
or recycled exactly as Apply does it. The queue lives in the job store and comes back after a restart, paused.

A job that ends with files waiting for approval stays an item, Apply's too, so it is found again after a restart. A file
approved on the Review screen, or sent back to be translated again, runs at once, before the items still waiting,
or as soon as the running job ends: the user asked for that file now."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from pathlib import Path
from typing import Any

from PySide6.QtCore import Property, QObject, Signal, Slot

from showrunner.app.jobs import approval
from showrunner.app.jobs.approval import Waiting
from showrunner.app.jobs.fresh import holding
from showrunner.app.jobs.queue import RUNNABLE, ItemState, can_retry, item_state, next_item, place
from showrunner.app.jobs.results import ResultStore
from showrunner.app.jobs.run import JobResult
from showrunner.app.jobs.store import FINAL, QueuedJob, QueueMark, StepState, UnresumableJobError
from showrunner.stages.subtitles.plan import EditsOf
from showrunner.ui.i18n.catalog import tr, tr_plural
from showrunner.ui.quick.jobs import Jobs, reason_text


class Queue(QObject):
    """`noted` is emitted when an add was queued or refused, for the window to show the queue and its note."""

    changed = Signal()
    noted = Signal()
    # The files that wait for approval, or are being translated again, changed.
    waiting_changed = Signal()

    def __init__(self, jobs: Jobs, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._jobs = jobs
        self._store = jobs.store
        self._items = self._store.queued()
        self._running: int | None = None  # the item whose job `Jobs` runs now
        self._going = False  # Start was pressed and neither Pause nor the end of the queue came since
        self._closing = False  # the window closes: a cancelled job is interrupted, not cancelled by the user
        self._note = ""
        self._waiting = approval.waiting(self._store)
        self._approved: list[int] = []  # jobs with a file the user approved or sent back, to run before the rest
        jobs.ended.connect(self._on_ended)
        jobs.started.connect(self._reload_waiting)
        jobs.held.connect(self._reload_waiting)
        self._rows: list[dict[str, Any]] | None = None  # what `rows` gives until the next change
        jobs.changed.connect(self._changed)

    def _changed(self) -> None:
        """The kept rows are forgotten before QML hears of the change, which reads them once for each row."""
        self._rows = None
        self.changed.emit()

    def _reload(self) -> None:
        self._items = self._store.queued()
        self._changed()

    def _set_note(self, text: str) -> None:
        self._note = text
        self._changed()

    # Adding

    def add(self, name: str, paths: Sequence[Path], create: Callable[[], int]) -> None:
        """Queue a place whose job `create` stores, unless a file of it is held by an unfinished item (`place`); a
        waiting item it holds every file of is replaced. Says what happened in the note."""
        placement = place(self._items, paths, self._running)
        if placement.clash is not None:
            self.refuse(tr("queue.note.clash", place=name, item=placement.clash.name))
            return
        job_id = create()
        for old in placement.replaces:
            self._store.discard(old.id)
        self._store.enqueue(job_id, name, paths)
        files = tr_plural("queue.files", len(paths))
        key = "queue.note.replaced" if placement.replaces else "queue.note.added"
        self._note = tr(key, place=name, files=files)
        self._reload()
        self.noted.emit()
        self._next()

    def refuse(self, text: str) -> None:
        """Say why a place was not queued."""
        self._set_note(text)
        self.noted.emit()

    # Running

    def _next(self) -> None:
        """Start the oldest item that can run, while the queue is going and no job runs; stop at the end."""
        if not self._going or self._running is not None or self._jobs.busy:
            return
        while (item := next_item(self._items)) is not None:
            self._running = item.id
            try:
                self._jobs.start(item.id, item.name, queued=True)
            except UnresumableJobError as error:
                self._running = None
                self._store.set_mark(item.id, QueueMark.UNREADABLE, str(error))
                self._items = self._store.queued()
                continue
            break
        else:
            self._going = False
        self._changed()

    def _on_ended(self, result: JobResult | None) -> None:
        # Apply's job too stays an item once a file waits, so it is found again after a restart.
        held = self._jobs.last
        waits = result is not None and any(r.state is StepState.HELD for r in result.steps)
        if waits and held is not None and held[0] not in {item.id for item in self._items}:
            self._store.enqueue(*held)
            self._items = self._store.queued()
        self._reload_waiting()
        if self._running is not None:
            if result is None:
                self._store.set_mark(self._running, QueueMark.FAILED, self._jobs.failure)
            elif result.cancelled and not self._closing:
                # Cancel from this tab, the Jobs tab or the top bar alike: the item does not start again by itself.
                self._store.set_mark(self._running, QueueMark.CANCELLED)
            self._running = None
            self._items = self._store.queued()
        self._run_approved()
        self._next()  # also after an Apply's job, which the queue waited for
        self._changed()

    def stop(self) -> None:
        """The window closes: start nothing more. The running item stops with its job and is interrupted, not
        cancelled, so the next start lists it to go on with."""
        self._going = False
        self._closing = True

    def resume(self) -> None:
        """Start what waited while files were cleared."""
        self._run_approved()
        self._next()

    def holding(self, paths: Iterable[Path]) -> Path | None:
        """The first of `paths` that an unfinished item holds."""
        return holding(self._items, paths, self._running)

    def forget_gone(self) -> None:
        """Items whose records Storage cleared leave the list."""
        self._reload()
        self._reload_waiting()

    # Approval

    @property
    def waiting(self) -> list[Waiting]:
        return self._waiting

    def _reload_waiting(self) -> None:
        found = approval.waiting(self._store)
        if found != self._waiting:
            self._waiting = found
            self.waiting_changed.emit()
            self._changed()  # a held item counts its waiting files

    def approve(self, files: Sequence[Waiting], results: ResultStore, edits_of: EditsOf) -> bool:
        """Approve the files; False where one has its subtitles made again first, and waits once more."""
        went = [approval.approve(self._store, results, file, edits_of) for file in files]
        self._run(file.job for file in files)
        return all(went)

    def without(self, file: Waiting, key: str, results: ResultStore, edits_of: EditsOf) -> None:
        approval.without(self._store, results, file, key, edits_of)
        self._run([file.job])

    def send_back(self, file: Waiting, results: ResultStore, edits_of: EditsOf, lines: int) -> None:
        approval.send_back(self._store, results, file, edits_of, lines)
        self._run([file.job])

    def _run(self, jobs: Iterable[int]) -> None:
        self._approved += [job for job in dict.fromkeys(jobs) if job not in self._approved]
        queued = {item.id for item in self._store.queued()}
        for job in self._approved:
            # A job held before the queue kept every such job (one that stopped with the app) becomes an item now.
            if job not in queued and (paths := self._store.paths(job)):
                self._store.enqueue(job, paths[0].stem, paths)
        self._items = self._store.queued()
        self._reload_waiting()
        self._run_approved()
        self._changed()

    def _run_approved(self) -> None:
        """Start the next job with an approved file, unless a job runs; it then starts once that one ends."""
        if self._running is not None or self._jobs.busy:
            return
        while self._approved:
            job = self._approved.pop(0)
            item = next((i for i in self._items if i.id == job), None)
            if item is None or item_state(item, False) not in RUNNABLE:
                continue
            self._running = item.id
            try:
                self._jobs.start(item.id, item.name, queued=True)
            except UnresumableJobError as error:
                self._running = None
                self._store.set_mark(item.id, QueueMark.UNREADABLE, str(error))
                self._items = self._store.queued()
                continue
            return

    @Slot()
    def start(self) -> None:
        self._going = True
        self._next()
        self._changed()

    @Slot()
    def pause(self) -> None:
        """Start no further item; the running one stops once its running step has ended."""
        self._going = False
        if self._running is not None:
            self._jobs.pause()
        self._changed()

    @Slot(int)
    def cancel(self, job_id: int) -> None:
        """Stop the running item at once; a file being written keeps its original."""
        if job_id == self._running:
            self._jobs.cancel()

    @Slot(int)
    def remove(self, job_id: int) -> None:
        if job_id != self._running:
            self._store.discard(job_id)
            self._reload()

    @Slot()
    def clear(self) -> None:
        """Remove every item but the running one: finished, failed and waiting items alike."""
        for item in self._items:
            if item.id != self._running:
                self._store.discard(item.id)
        self._reload()

    @Slot(int)
    def retry(self, job_id: int) -> None:
        """Make a failed or cancelled item wait again and start the queue, as Start does."""
        item = next((i for i in self._items if i.id == job_id), None)
        if item is not None and can_retry(item, item_state(item, item.id == self._running)):
            self._store.retry(job_id)
            self._items = self._store.queued()
            self.start()

    # What QML draws

    @Property(bool, notify=changed)
    def going(self) -> bool:
        return self._going

    @Property(bool, notify=changed)
    def can_start(self) -> bool:
        return not self._going and next_item(self._items) is not None

    @Property(bool, notify=changed)
    def can_clear(self) -> bool:
        return any(item.id != self._running for item in self._items)

    @Property(str, notify=changed)
    def note(self) -> str:
        return self._note

    @Property(str, notify=changed)
    def status(self) -> str:
        """The queue's line over its items: how many wait, and whether it runs."""
        waiting = sum(
            item_state(i, i.id == self._running) in (ItemState.WAITING, ItemState.INTERRUPTED) for i in self._items
        )
        count = tr_plural("queue.waiting", waiting)
        if self._running is not None:
            return tr("queue.status.running" if self._going else "queue.status.pausing", count=count)
        return count

    @Property(int, notify=changed)
    def active(self) -> int:
        """The row the tab keeps in view: the running item; -1 when none runs."""
        return next((n for n, item in enumerate(self._items) if item.id == self._running), -1)

    @Property(list, notify=changed)
    def rows(self) -> list[dict[str, Any]]:
        if self._rows is None:
            self._rows = [self._row(item) for item in self._items]
        return self._rows

    def _row(self, item: QueuedJob) -> dict[str, Any]:
        running = item.id == self._running
        state = item_state(item, running)
        files = tr_plural("queue.files", len(item.paths))
        view = self._jobs.view if running else {}
        done = sum(s in FINAL for s in item.states)
        if state is ItemState.RUNNING:
            detail = view.get("line", "")
        elif state is ItemState.INTERRUPTED:
            detail = tr("queue.detail.interrupted", done=done, total=len(item.states))
        elif state is ItemState.FAILED:
            detail = tr("queue.detail.failed", reason=reason_text(item.reason or item.message))
        elif state is ItemState.CHANGED:
            # Every step has ended and none failed: the rest changed on disk, or follow a step of their file that did.
            written = sum(s is StepState.DONE for s in item.states)
            detail = tr("queue.detail.changed", done=written, total=len(item.states), left=len(item.states) - written)
        elif state is ItemState.HELD:
            detail = tr_plural("queue.detail.held", sum(w.job == item.id for w in self._waiting))
        elif state in (ItemState.CANCELLED, ItemState.UNREADABLE):
            detail = tr(f"queue.detail.{state.value}")
        else:
            detail = ""
        return {
            "id": item.id,
            "name": item.name,
            "files": files,
            "state": state.value,
            "state_text": tr(f"queue.state.{state.value}"),
            "detail": detail,
            "fraction": view.get("fraction", 0.0)
            if running
            else 1.0
            if state is ItemState.DONE
            else done / max(len(item.states), 1),
            "can_remove": not running,
            "can_cancel": running,
            "can_retry": can_retry(item, state),
        }
