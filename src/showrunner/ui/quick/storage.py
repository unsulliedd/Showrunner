"""Settings → Storage: what the app keeps on disk, each kind with its size and its Clear.

Sizes are measured, and a kind is cleared, on a pool thread. Every Clear and Remove is refused while a job runs,
checked on the window's thread as the click is handled; while a Clear runs, no job starts (`Jobs.clearing`). A model
is removed in the same step as its checks, so no server or download can begin in between.
"""

from __future__ import annotations

import logging
from functools import partial
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import Property, QObject, QUrl, Signal, Slot
from PySide6.QtGui import QDesktopServices

from showrunner.app.ai import ServerState
from showrunner.app.library.loader import BackgroundJob
from showrunner.app.settings.app_settings import load_settings
from showrunner.app.storage import usage
from showrunner.app.storage.paths import data_dir
from showrunner.tools.ai.models import APP_MODELS, AppModel
from showrunner.ui.i18n.catalog import tr, tr_plural
from showrunner.ui.quick.server import LlamaServerView, model_title

if TYPE_CHECKING:
    from showrunner.ui.quick.window import WindowController

_log = logging.getLogger(__name__)

MODELS = "models"
# The rows in their order. Only the kept results ask before they are cleared: hours of work go with them.
ROWS = (usage.Kind.RESULTS, usage.Kind.INSTALLERS, usage.Kind.LEFTOVERS, usage.Kind.CACHE, MODELS, usage.Kind.JOBS)
_UNITS = (("common.size_gb", 1000**3), ("common.size_mb", 1000**2), ("common.size_kb", 1000))


def size(amount: int) -> str:
    """Decimal units, as the model menu and the downloads say sizes."""
    for key, unit in _UNITS:
        if amount >= unit:
            return tr(key, value=f"{amount / unit:.1f}")
    return tr("common.size_b", value=amount)


class Storage(QObject):
    """`app.settings.storage`."""

    changed = Signal()

    def __init__(self, window: WindowController, server: LlamaServerView, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._window = window
        self._server = server
        self._usage: usage.Usage | None = None  # None while it is measured
        self._measuring = 0  # the newest measure asked for; an older one's answer is dropped
        self._question: dict[str, Any] = {}
        self._notice: dict[str, str] = {}
        self._held = (False, False, False)  # what holds the buttons back, as last drawn
        for signal in (window.jobs.started, window.jobs.ended, window.apply_changed, server.changed):
            signal.connect(self._follow)

    # What the section reads

    @Property(list, notify=changed)
    def rows(self) -> list[dict[str, Any]]:
        return [self._row(key) for key in ROWS]

    @Property(str, notify=changed)
    def place(self) -> str:
        return str(data_dir())

    @Property(str, notify=changed)
    def total(self) -> str:
        return tr("prefs.storage.total", size=size(self._usage.total)) if self._usage is not None else ""

    @Property(str, notify=changed)
    def keep_days(self) -> str:
        return str(load_settings().value.keep_days)

    @Property("QVariantMap", notify=changed)
    def question(self) -> dict[str, Any]:
        """The question before the kept results or a model go; empty when there is none."""
        return self._question

    @Property("QVariantMap", notify=changed)
    def notice(self) -> dict[str, str]:
        """What the last Clear or Remove did; empty before one."""
        return self._notice

    @property
    def measuring(self) -> bool:
        return self._usage is None

    @property
    def clearing(self) -> bool:
        return self._window.jobs.clearing

    # Actions

    @Slot()
    def open(self) -> None:
        """The section shows: the sizes are measured again."""
        self._notice = {}
        self.measure()

    def measure(self) -> None:
        self._measuring += 1
        self._usage = None
        self.changed.emit()
        job = BackgroundJob(partial(usage.measure, self._window.jobs.store))
        job.finished.connect(partial(self._on_measured, self._measuring))
        job.failed.connect(partial(self._on_measure_failed, self._measuring))
        job.start()

    @Slot(str)
    def clear(self, key: str) -> None:
        if key not in set(usage.Kind) or self._refused():
            return
        if key != usage.Kind.RESULTS:
            self._clear(usage.Kind(key))
            return
        held = self._usage.sizes.get(usage.Kind.RESULTS, 0) if self._usage is not None else 0
        self._ask(
            key,
            tr("prefs.storage.ask.results.title", size=size(held)),
            tr("prefs.storage.ask.results.text"),
            tr("prefs.storage.clear.yes"),
        )

    @Slot(str)
    def remove(self, model_id: str) -> None:
        model = _model(model_id)
        if model is None or self._usage is None or self._refused(model=True):
            return
        self._ask(
            model_id,
            tr(
                "prefs.storage.ask.model.title",
                model=model_title(model),
                size=size(self._usage.models.get(model_id, 0)),
            ),
            tr("prefs.storage.ask.model.text"),
            tr("prefs.storage.remove.yes"),
        )

    @Slot(bool)
    def answer(self, yes: bool) -> None:
        """The answer to `question`. What held the buttons back is checked again: it may have begun meanwhile."""
        key, self._question = self._question.get("key", ""), {}
        self.changed.emit()
        if not yes or not key:
            return
        if (model := _model(key)) is not None:
            self._remove(model)
        elif not self._refused():
            self._clear(usage.Kind.RESULTS)

    @Slot(str)
    def set_keep_days(self, text: str) -> None:
        """A field left empty or holding no whole number leaves the keep time as it is."""
        text = text.strip()
        if text.isascii() and text.isdigit():
            self._window.settings._remember(keep_days=int(text))
        self.changed.emit()

    @Slot()
    def open_folder(self) -> None:
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(data_dir())))

    # Inside

    def _row(self, key: str) -> dict[str, Any]:
        found = self._usage
        row: dict[str, Any] = {
            "key": str(key),
            "title": tr(f"prefs.storage.{key}"),
            "about": tr(f"prefs.storage.{key}.about"),
            "measuring": found is None,
            "size": "",
            "button": tr("prefs.storage.clear.ask" if key == usage.Kind.RESULTS else "prefs.storage.clear"),
            "offered": True,
            "enabled": False,
            "wait": self._wait(),
            "models": [],
        }
        if found is None:
            row["offered"] = key != MODELS  # which models are there is not known yet
            return row
        if key == MODELS:
            refusal = self._model_refusal()
            row["offered"] = False
            row["size"] = "" if found.models else tr("prefs.storage.none")
            row["models"] = [
                {
                    "id": model.id,
                    "name": model_title(model),
                    "size": size(found.models[model.id]),
                    "enabled": not (refusal or row["wait"] or self.clearing),
                    "refusal": refusal,
                }
                for model in APP_MODELS
                if model.id in found.models
            ]
            return row
        held = found.sizes.get(usage.Kind(key), 0)
        row["size"] = size(held) if held else tr("prefs.storage.none")
        row["offered"] = bool(held)
        row["enabled"] = not (row["wait"] or self.clearing)
        return row

    def _wait(self) -> str:
        # `applying` holds during a Clear too, which is not a job to wait for.
        return tr("prefs.storage.wait.job") if self._window.applying and not self.clearing else ""

    def _model_refusal(self) -> str:
        """Why a model cannot go now, besides a running job."""
        if self._server.status().state in (ServerState.STARTING, ServerState.RUNNING):
            return tr("prefs.storage.wait.server")
        return tr("prefs.storage.wait.download") if self._server.downloading_model() is not None else ""

    def _refused(self, model: bool = False) -> bool:
        """Whether a Clear or a Remove is held back right now; said in the notice where the reason is one to know."""
        reason = self._wait() or (self._model_refusal() if model else "")
        if reason:
            self._say(reason, "drop")
        return bool(reason) or self.clearing

    def _ask(self, key: str, title: str, text: str, yes: str) -> None:
        self._question = {"key": key, "title": title, "text": text, "yes": yes}
        self.changed.emit()

    def _clear(self, kind: usage.Kind) -> None:
        self._notice = {}
        self._hold(True)
        job = BackgroundJob(partial(usage.clear, kind, self._window.jobs.store))
        job.finished.connect(partial(self._on_cleared, kind))
        job.failed.connect(self._on_clear_failed)
        job.start()

    def _hold(self, on: bool) -> None:
        """While on, no job starts; the queue goes on once it is off."""
        self._window.jobs.clearing = on
        self._window.apply_changed.emit()
        if not on:
            self._window.queue.resume()
        self.changed.emit()

    def _remove(self, model: AppModel) -> None:
        if self._refused(model=True):
            return
        cleared = usage.remove_model(model)
        self._report(cleared, model_title(model))
        self._server.changed.emit()  # the model file reads as not downloaded
        self._window.found.programs_changed.emit()
        self.measure()

    def _on_cleared(self, kind: usage.Kind, cleared: usage.Cleared) -> None:
        try:
            self._report(cleared, tr(f"prefs.storage.{kind}.cleared"))
            self._show_cleared(kind)
        finally:
            self._hold(False)
            self.measure()

    def _on_clear_failed(self, error: Exception) -> None:
        _log.error("Clearing failed: %s", error)
        self._say(tr("prefs.storage.failed", error=error), "drop")
        self._hold(False)
        self.measure()

    def _show_cleared(self, kind: usage.Kind) -> None:
        """The views forget what was read from what is gone."""
        window = self._window
        if kind is usage.Kind.RESULTS:
            window.workspace.replan()
            window.review_screen.refresh()
            window.jobs.judge_again()
        elif kind is usage.Kind.JOBS:
            window.queue.forget_gone()

    def _report(self, cleared: usage.Cleared, what: str) -> None:
        if cleared.in_use:
            self._say(tr_plural("prefs.storage.in_use", cleared.in_use, size=size(cleared.freed)), "change")
        else:
            self._say(tr("prefs.storage.done", size=size(cleared.freed), what=what), "add")

    def _say(self, text: str, tone: str) -> None:
        self._notice = {"text": text, "tone": tone}
        self.changed.emit()

    def _on_measured(self, asked: int, found: usage.Usage) -> None:
        if asked == self._measuring:
            self._usage = found
            self.changed.emit()

    def _on_measure_failed(self, asked: int, error: Exception) -> None:
        _log.error("Measuring what the app keeps failed: %s", error)
        if asked == self._measuring:
            self._say(tr("prefs.storage.failed_measure", error=error), "drop")

    def _follow(self) -> None:
        """Drawn again only where what holds a button back changed, not on every step of a model's download."""
        held = (
            self._window.applying,
            self._server.status().state in (ServerState.STARTING, ServerState.RUNNING),
            self._server.downloading_model() is not None,
        )
        if held != self._held:
            self._held = held
            self.changed.emit()


def _model(model_id: str) -> AppModel | None:
    return next((model for model in APP_MODELS if model.id == model_id), None)
