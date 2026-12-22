"""The programs the window works with, as found on this machine, the AI server's state, and the list of languages
MKVToolNix knows.

All are read on pool threads. Which stages plan depends on the programs found and on the AI server, so the open place
plans again when they are known or change; unfinished jobs are offered once, at the first check, since resuming one
runs them. The AI server is a program the user starts and stops at will, so it is asked again by itself while it does
not answer, and whenever the app comes back to the front.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QGuiApplication

from showrunner.app.ai import AI, AiStatus, ServerState, ServerStatus, default_model
from showrunner.app.dependencies.service import check, programs_from
from showrunner.app.languages import read_languages, use_languages
from showrunner.app.library.loader import BackgroundJob
from showrunner.app.rules import RULES
from showrunner.tools.ai import LlamaCppBackend
from showrunner.tools.dependencies.detect import State
from showrunner.tools.dependencies.specs import SPEC_BY_ID, SPECS
from showrunner.ui.i18n.catalog import tr
from showrunner.ui.quick.jobs import Jobs
from showrunner.ui.quick.preview import backend_name, model_name
from showrunner.ui.quick.workspace import Statuses, Workspace

_log = logging.getLogger(__name__)

# The programs the first-run screen shows: the ones that read and write the files.
SHOWN_PROGRAMS: tuple[str, ...] = ("mkvtoolnix", "ffmpeg")
# The programs listed in the status bar with the AI server: the ones every plan depends on.
_PLANNED_PROGRAMS: tuple[str, ...] = (*SHOWN_PROGRAMS, "tesseract")
# The dependencies no job reads, left out of the window's check: the AI servers are asked by `AI` (`check_ai`), and
# the player is the drawer's. Every other dependency is checked, so one added later reaches the jobs without a list to
# update here.
NOT_PLANNED: frozenset[str] = frozenset({"ollama", "llama_cpp", "libmpv"})
# How often the AI server is asked again while it does not answer.
AI_RETRY_MS = 30_000


def _planned_with(status: AiStatus | None) -> tuple[str, tuple[str, ...]] | None:
    """What the plans take from an answer of the AI server: nothing while none runs."""
    return (status.backend, status.models) if status is not None and status.running else None


def check_shown() -> Statuses:
    return {spec.id: check(spec) for spec in SPECS if spec.id not in NOT_PLANNED}


class FoundPrograms(QObject):
    programs_changed = Signal()
    languages_read = Signal()  # MKVToolNix's list of languages arrived, or its absence is known
    ai_changed = Signal()  # the AI server started or stopped answering, or its models changed
    ai_answered = Signal()  # an ask of the AI servers came back, changed or not
    rules_read = Signal()  # the cleanup rule book was read the first time

    def __init__(
        self,
        workspace: Workspace,
        jobs: Jobs,
        statuses: Callable[[], Statuses] = check_shown,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._workspace = workspace
        self._jobs = jobs
        self._check = statuses
        self._offered = False  # unfinished jobs are offered once, when the programs are first known
        self.known_codes: frozenset[str] | None = None  # the codes MKVToolNix accepts; None without it
        self._languages_from: Path | None = None  # the mkvmerge whose list of languages was asked for
        self._asking_ai = False
        self._ai_again = False  # asked `now` while a check was on its way: ask once more when it lands
        self._asking_rules = False
        self._ai_before: AiStatus | None = None  # the answer the plans had when the server was last asked
        # The llama.cpp server the app started, as Settings shows it, for the status bar while it loads.
        self.own_server: Callable[[], ServerStatus] = lambda: ServerStatus(ServerState.STOPPED)
        # What the app's model download says while it runs ("Qwen3.5 9B is downloading, …"); empty while none does.
        self.own_download: Callable[[], str] = lambda: ""
        # Each new plan asks the AI server again once its last answer is old, so the plans follow it within moments.
        workspace.rebuilt.connect(self.check_ai)
        self._ai_retry = QTimer(self)
        self._ai_retry.setInterval(AI_RETRY_MS)
        self._ai_retry.timeout.connect(self._retry_ai)

    def watch_ai(self) -> None:
        """Ask the AI server again by itself: every half minute while it does not answer, and whenever the app comes
        to the front. The running app turns this on; a window made for a test asks only when told to."""
        self._ai_retry.start()
        app = QGuiApplication.instance()
        if isinstance(app, QGuiApplication):
            app.applicationStateChanged.connect(self._on_app_state)

    def _retry_ai(self) -> None:
        status = AI.status()
        if status is None or not status.running:
            self.check_ai(now=True)

    def _on_app_state(self, state: Qt.ApplicationState) -> None:
        # Back at the front: the user may have started the server or pulled a model meanwhile.
        if state == Qt.ApplicationState.ApplicationActive:
            self.check_ai(now=True)

    def check_ai(self, now: bool = False) -> None:
        """Ask the AI server in the background when its last answer is old, or `now`. Plans read the last answer
        meanwhile; a different answer plans the place again."""
        if self._asking_ai:
            # The answer on its way may predate what made this ask, such as a server that just started.
            self._ai_again = self._ai_again or now
            return
        if not (now or AI.stale()):
            return
        self._asking_ai = True
        self._ai_before = AI.status()
        # Bound slots, as for the programs.
        job = BackgroundJob(AI.check)
        job.finished.connect(self._on_ai)
        job.failed.connect(self._on_ai_failed)
        job.start()

    def _on_ai(self, status: AiStatus) -> None:
        self._asking_ai = False
        self.ai_answered.emit()
        if status != self._ai_before:
            if not status.running:
                _log.info("The AI server does not answer: %s", status.detail)
            self.ai_changed.emit()
            self.programs_changed.emit()
            # A plan holds Apply back while it runs, so an answer the plans read as before (the first answer that
            # no server runs) plans nothing again.
            if _planned_with(status) != _planned_with(self._ai_before):
                self._workspace.replan()
                self._workspace.sweep_soon()
        self._ask_again()

    def server_ended(self, name: str) -> None:
        """The app's own server `name` ended: its last answer goes at once, so the status bar, Settings and the plans
        stop counting on it now rather than at the next answer; the servers are then asked again."""
        before = AI.status()
        status = AI.ended(name)
        if status is not None and status != before:
            self.ai_answered.emit()
            self.ai_changed.emit()
            self.programs_changed.emit()
            if _planned_with(status) != _planned_with(before):
                self._workspace.replan()
                self._workspace.sweep_soon()
        self.check_ai(now=True)

    def _on_ai_failed(self, error: Exception) -> None:
        self._asking_ai = False
        _log.error("Asking the AI server failed: %s", error)
        self._ask_again()

    def _ask_again(self) -> None:
        if self._ai_again:
            self._ai_again = False
            self.check_ai(now=True)

    def refresh(self) -> None:
        self.check_ai(now=True)
        self._load_rules()
        # Bound slots: a check that ends after the window is gone reaches nothing, as Qt drops a deleted receiver.
        job = BackgroundJob(self._check)
        job.finished.connect(self._on_statuses)
        job.failed.connect(self._on_check_failed)
        job.start()

    def _on_check_failed(self, error: Exception) -> None:
        _log.error("Checking the programs failed: %s", error)
        self._set_statuses({})

    def _on_statuses(self, statuses: Statuses) -> None:
        self._set_statuses(statuses)

    def _set_statuses(self, statuses: Statuses) -> None:
        self._workspace.statuses = statuses
        self._load_languages(programs_from(statuses).mkvmerge)
        self.programs_changed.emit()
        self._workspace.replan()  # which stages plan depends on the programs found
        self._workspace.sweep()
        if not self._offered:
            # Jobs are offered once the programs are known, since resuming one runs them.
            self._offered = True
            self._jobs.check_unfinished()

    def _load_rules(self) -> None:
        """Read the cleanup rule book once, in the background: the built-in sets take seconds to read and check, which
        held the window from opening. Plans made meanwhile know no rule set; the book plans the place again."""
        if self._asking_rules or self._workspace.rules_known:
            return
        self._asking_rules = True
        job = BackgroundJob(RULES.book)
        job.finished.connect(self._on_rules)
        job.failed.connect(self._on_rules_failed)
        job.start()

    def _on_rules(self, _book: object) -> None:
        self._asking_rules = False
        self._workspace.rules_known = True
        self._workspace.rules_changed()  # plans again, the other places a moment later
        self.rules_read.emit()

    def _on_rules_failed(self, error: Exception) -> None:
        self._asking_rules = False
        _log.error("Reading the cleanup rules failed: %s", error)

    def _load_languages(self, mkvmerge: Path | None) -> None:
        """Read MKVToolNix's list of languages once per program: the picker works without it, and with it gains the
        codes babelfish lacks and the check of a typed tag. Asked in the background, taken here, where languages are
        read."""
        if self._languages_from == mkvmerge and (mkvmerge is None or self.known_codes is not None):
            return
        self._languages_from = mkvmerge
        job = BackgroundJob(partial(read_languages, mkvmerge))
        job.finished.connect(self._on_languages_read)
        job.failed.connect(self._on_languages_read)
        job.start()

    def _on_languages_read(self, rows: object) -> None:
        codes = use_languages(rows) if isinstance(rows, tuple) else use_languages(None)
        changed, self.known_codes = codes != self.known_codes, codes
        self.languages_read.emit()
        if changed:
            # A saved choice of a code that only MKVToolNix lists can now be read; the same list plans nothing again.
            self._workspace.replan()
            self._workspace.sweep_soon()

    @property
    def programs(self) -> list[dict[str, Any]]:
        """The programs of the first-run screen."""
        return [self._row(spec_id) for spec_id in SHOWN_PROGRAMS]

    @property
    def status_programs(self) -> list[dict[str, Any]]:
        """Every program the plans use, and the AI server with the model chosen in Settings, for the status bar."""
        return [*(self._row(spec_id) for spec_id in _PLANNED_PROGRAMS), self._ai_row()]

    def _row(self, spec_id: str) -> dict[str, Any]:
        statuses = self._workspace.statuses
        name = tr(SPEC_BY_ID[spec_id].name_key)
        status = statuses.get(spec_id) if statuses is not None else None
        state = "checking" if statuses is None else (status.state.value if status else State.MISSING.value)
        version = (status.version or "") if status is not None else ""
        about = tr(f"program.about.{spec_id}")
        where = status.path if status is not None else None
        return {
            "id": spec_id,
            "name": name,
            "about": about,
            "state": state,
            "found": state == State.FOUND.value,
            "version": version,
            "status": tr(f"program.state.{state}", name=name, version=version),
            "tip": tr("program.where", path=where, about=about) if where is not None else about,
        }

    def _ai_row(self) -> dict[str, Any]:
        """The AI server's row, from its last answer: never by running its command, which on some systems starts
        the server's own app."""
        status = AI.status()
        backend = AI.backend.name
        # Named as everywhere else: while none answers and none is picked, every backend that would do.
        name = backend_name()
        model = default_model()
        own = self.own_server()
        downloading = self.own_download()
        if downloading and (status is None or not status.running):
            # Nothing else answers: the server that will be used waits for its model.
            backend, state = LlamaCppBackend.name, "downloading"
            name = tr(SPEC_BY_ID[backend].name_key)
        elif own.state is ServerState.STARTING and (status is None or not status.running):
            # Nothing else answers: the server that will be used is the one loading.
            backend, state = LlamaCppBackend.name, "starting"
            name = tr(SPEC_BY_ID[backend].name_key)
        elif status is None:
            state = "checking"
        elif not status.running:
            state = State.STOPPED.value
        elif not model:
            state = "no_model"
        elif model not in status.models:
            state = "model_missing"
        else:
            state = "running"
        return {
            "id": backend,
            "name": name,
            "about": tr(f"program.about.{backend}"),
            "state": state,
            "found": state == "running",
            "version": "",
            "status": downloading
            if state == "downloading"
            else tr(f"program.state.{state}", name=name, version="", model=model_name(model)),
            "tip": tr(f"program.about.{backend}"),
        }
