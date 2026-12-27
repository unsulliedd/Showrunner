"""Settings → Programs: every external program with its status, and the ways to locate, download or look it up.

Checks and downloads run on a pool thread; their results come back through a bridge's signals, which Qt delivers on
the GUI thread, so the window keeps painting and Cancel stays live. A download is confirmed first, and an installer
is started only after a second yes; both questions are QML popups over `question`.

Remove… moves the app's own folder of a program to the Recycle Bin. It is refused while a job runs or the app's
llama.cpp server runs, checked on the window's thread in the same step that moves the folder aside, so nothing can
start the program in between; sizing it and recycling it run on a pool thread.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from PySide6.QtCore import Property, QObject, QThreadPool, QUrl, Signal, Slot
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QFileDialog

from showrunner.app.ai import models as app_models
from showrunner.app.dependencies import service
from showrunner.app.settings.app_settings import load_settings
from showrunner.tools.ai.models import AppModel
from showrunner.tools.dependencies.detect import DependencyStatus, Location, State, file_name
from showrunner.tools.dependencies.install import OTHER_SYSTEM, DownloadPlan, InstallCancelledError, system_tag
from showrunner.tools.dependencies.remove import Refused
from showrunner.tools.dependencies.specs import SPEC_BY_ID, SPECS, Archive, DependencySpec, PinnedFiles
from showrunner.tools.meaning.model import TOKENIZERS_VERSION
from showrunner.tools.process import ProcessError
from showrunner.ui.i18n.catalog import tr
from showrunner.ui.quick.server import LLAMA_CPP, gigabytes, model_title

_TONE = {
    State.FOUND: "add",
    State.OUTDATED: "change",
    State.BROKEN: "drop",
    State.MISSING: "drop",
    State.STOPPED: "change",
}
# The groups the section shows, in their order, each with its programs in order. Grouping is how the page reads, not
# what a program is, so it lives here rather than in the specs.
GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("video", ("mkvtoolnix", "ffmpeg", "libmpv")),
    ("ocr", ("tesseract",)),
    ("sync", ("alass", "lapse")),
    ("speech", ("silero", "meaning", "speech", "turkish")),
    ("ai", ("ollama", "llama_cpp")),
)
# Counted as found in a group's heading: installed, whether or not its server runs.
_PRESENT = frozenset({State.FOUND, State.STOPPED})
# The programs whose state is whether their server answers.
SERVERS = ("ollama", "llama_cpp")
# Windows Settings' list of installed apps, where a program with its own installer is removed.
INSTALLED_APPS = "ms-settings:appsfeatures"


def _megabytes(size: int) -> str:
    return tr("common.size_mb", value=f"{size / 1_000_000:,.1f}")


def _python(tag: str) -> str:
    """The Python version of a system tag: `cp314-win_amd64` is 3.14."""
    digits = tag.split("-", 1)[0].removeprefix("cp").rstrip("t")
    return f"{digits[0]}.{digits[1:]}" if len(digits) > 1 else tag


def _bundle_problem(detail: str) -> str:
    """Why an installed bundle does not run, in the user's words where the app knows the reason."""
    made = detail.removeprefix(f"{OTHER_SYSTEM}: ")
    if made == detail:
        return detail.splitlines()[0] if detail else ""
    now = system_tag()
    if _python(made) != _python(now):
        return tr("dependencies.bundle.other_python", made=_python(made), now=_python(now))
    return tr("dependencies.bundle.other_system", made=made, now=now)


def _bundle_row(spec: DependencySpec, source: PinnedFiles, status: DependencyStatus | None) -> dict[str, Any]:
    """A bundle's row: the app's own download only, so no Locate, no search and no build choice; its problem, where
    it does not run, said on a line of its own."""
    found = _program_row(spec, status, False)
    details: list[str] = []
    problem = ""
    if status is not None and status.state is State.FOUND and status.path is not None:
        version = tr(
            f"dependencies.bundle_version.{spec.id}",
            version=source.version,
            runtime=source.runtime,
            tokenizers=TOKENIZERS_VERSION,
        )
        location = tr(f"dependencies.location.{status.location.value}") if status.location else ""
        details = [tr("dependencies.version_location", version=version, location=location), str(status.path.parent)]
    elif status is not None and status.state is State.BROKEN:
        problem = _bundle_problem(status.detail)
        # Its files are of no use as they are: getting it is a first download, not a repeat.
        found["download"] = tr("dependencies.download")
    tag = system_tag()
    for_system = tag in dict(source.files)
    if not for_system:
        details = [tr("dependencies.not_for_system", tag=tag)]
    # A found bundle is loaded at every start, and on Windows its library then holds the folder a new copy would
    # replace; its files are pinned, so a second download would bring the same bytes anyway.
    downloadable = for_system and not (status is not None and status.state is State.FOUND)
    return found | {"details": details, "problem": problem, "locatable": False, "downloadable": downloadable}


def row(spec: DependencySpec, status: DependencyStatus | None, has_user_path: bool) -> dict[str, Any]:
    """What one program's row shows: its state, version and place, what it turns on and its actions."""
    if isinstance(spec.source, PinnedFiles):
        return _bundle_row(spec, spec.source, status)
    return _program_row(spec, status, has_user_path)


def _program_row(spec: DependencySpec, status: DependencyStatus | None, has_user_path: bool) -> dict[str, Any]:
    if status is None:
        state, tone = tr("dependencies.state.checking"), "faint"
    elif status.state is State.OUTDATED:
        state, tone = tr("dependencies.state.outdated", version=spec.min_version), _TONE[status.state]
    else:
        state, tone = tr(f"dependencies.state.{status.state.value}"), _TONE[status.state]
    details: list[str] = []
    if status is not None and status.path is not None:
        version = (
            tr("dependencies.version", version=status.version) if status.version else tr("dependencies.no_version")
        )
        if status.location:
            location = tr(f"dependencies.location.{status.location.value}")
            version = tr("dependencies.version_location", version=version, location=location)
        details += [version, str(status.path)]
    elif status is not None and status.version:
        # A server answers, from a program installed where the search does not look.
        details.append(tr("dependencies.version", version=status.version))
    if status is not None and status.state is State.BROKEN and status.detail:
        details.append(status.detail.splitlines()[0])
    # Whether a newer version exists is known only after asking its source, so a program found and working offers a
    # quiet Download again; Update is for one older than Showrunner needs.
    missing = status is None or status.state is State.MISSING
    found = status is not None and status.state is State.FOUND
    outdated = status is not None and status.state is State.OUTDATED
    download = "download" if missing else "update" if outdated else "download_again"
    return {
        "id": spec.id,
        "name": tr(spec.name_key),
        "state": state,
        "tone": tone,
        "pulses": 2 if status is None else 0,  # the lines that pulse while the program is checked
        "details": details,
        "unlocks": tr("dependencies.unlocks", features=_features(spec)),
        "user_path": has_user_path,
        "download": tr(f"dependencies.{download}"),
        "download_kind": "outline" if found else "primary",
        "variants": [
            {"id": variant.id, "label": tr(f"dependencies.variant.{variant.id}")}
            for variant in spec.source.variants
            if len(spec.source.variants) > 1
        ],
        "problem": "",
        "locatable": True,
        "downloadable": True,
    }


def _features(spec: DependencySpec) -> str:
    return tr("common.list_separator").join(tr(f"feature.{feature.value}") for feature in spec.features)


def removal_fields(
    status: DependencyStatus | None, own: bool, pending: str, refusal: str = "", wait: str = ""
) -> dict[str, Any]:
    """What a card adds for Remove: Remove… where the app's own folder is there (`own`), whatever copy is in use, held
    back by `refusal` (said beside it) or `wait` (said when the pointer is over it); "Removed at the next start" with
    Keep it where the removal waits for that, for the reason `pending`; and, for a copy found elsewhere, where it came
    from."""
    if pending:
        return {
            "removable": False,
            "remove_enabled": False,
            "remove_refusal": "",
            "remove_wait": "",
            "pending": True,
            "where": pending,
            "installed_apps": False,
            "state": tr("dependencies.state.pending"),
            "tone": "change",
            "details": [],
            "problem": "",
            "locatable": False,
            "downloadable": False,
            "user_path": False,
        }
    place = status.location if status is not None else None
    return {
        "removable": own,
        "remove_enabled": own and not refusal and not wait,
        "remove_refusal": refusal if own else "",
        "remove_wait": wait if own and not refusal else "",
        "pending": False,
        "where": tr(f"dependencies.where.{place.value}") if place and place is not Location.TOOLS else "",
        "installed_apps": place is Location.INSTALL_DIR,
    }


def group(key: str, rows: list[dict[str, Any]], statuses: list[DependencyStatus | None]) -> dict[str, Any]:
    """A group's heading, with how many of its programs are found once every one was checked, over its rows."""
    found = sum(1 for status in statuses if status is not None and status.state in _PRESENT)
    checked = all(status is not None for status in statuses)
    return {
        "name": tr(f"prefs.programs.group.{key}"),
        "found": tr("prefs.programs.group.found", found=found, total=len(rows)) if checked else "",
        "rows": rows,
    }


class _Bridge(QObject):
    """Carries a job's results to the GUI thread. It has no parent: the job keeps it alive, so a job that ends after
    the window closed emits into an object that still exists, and Qt drops signals whose receiver is gone."""

    progress = Signal(object, object)
    finished = Signal(object)
    failed = Signal(object)


class Programs(QObject):
    """`statuses_changed` fires after a program was checked, located, forgotten or installed, for the window's
    status bar, home card and plans."""

    changed = Signal()
    status_changed = Signal()  # the bar: its message and progress, which move on every downloaded block
    statuses_changed = Signal()
    model_asked = Signal(object)  # llama.cpp was installed with its model ticked: download that model now

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._cancel = threading.Event()
        self._bridge: _Bridge | None = None
        self._job_name = ""
        self._on_done: Callable[[Any], None] = lambda _: None
        self._on_progress: Callable[[int, int | None], None] | None = None
        self._statuses: dict[str, DependencyStatus] = {}
        self._message = ""
        self._tone = ""
        self._progress = -1.0  # a fraction while a download knows its size, else -1
        self._cancellable = False
        self._under_way = False  # the message is of work still going on; else it stays until Done
        self._closed = False  # Settings was closed since the section last showed
        self._checking: frozenset[str] = frozenset()  # the programs being checked, said on their cards
        self._question: dict[str, Any] = {}
        self._answer: Callable[[], None] = lambda: None
        self._focus = ""
        # The model ticked in llama.cpp's download question, downloaded once the program is installed.
        self._with_model: AppModel | None = None
        self._on_no: Callable[[], None] = lambda: None
        # What holds Remove back, read when the cards are drawn; the window sets both.
        self.job_running: Callable[[], bool] = lambda: False
        self.server_running: Callable[[], bool] = lambda: False
        self._own: set[str] = set()  # the programs whose own folder is in the tools folder
        self._pending: dict[str, str] = {}  # removed at the next start, each with why not now
        self._removing = ""  # the program whose removal is under way, said on its button
        self._refused: dict[str, Refused] = {}  # the Recycle Bin did not take them at this start: asked once shown
        self._problems: dict[str, str] = {}  # a delete for good that failed part way, said on the card

    # What the section reads

    @Property(list, notify=changed)
    def rows(self) -> list[dict[str, Any]]:
        shown = []
        for spec in SPECS:
            status = self._statuses.get(spec.id)
            found = row(spec, status, service.user_path(spec.id) is not None)
            refusal = tr("dependencies.remove.server") if spec.id == LLAMA_CPP and self.server_running() else ""
            wait = tr("dependencies.remove.job") if self.job_running() else ""
            found |= removal_fields(status, spec.id in self._own, self._pending.get(spec.id, ""), refusal, wait)
            found["remove"] = tr(
                "dependencies.remove.under_way" if spec.id == self._removing else "dependencies.remove"
            )
            if problem := self._problems.get(spec.id):
                found |= {"problem": problem, "downloadable": True}
            if spec.id in self._checking and status is not None:
                # What was known gives way to as many pulsing lines, so the card keeps its height.
                lines = len(found["details"])
                found |= {
                    "state": tr("dependencies.state.checking"),
                    "tone": "faint",
                    "details": [],
                    "pulses": lines,
                }
            shown.append(found)
        return shown

    @Property(list, notify=changed)
    def groups(self) -> list[dict[str, Any]]:
        rows = {found["id"]: found for found in self.rows}
        return [
            group(key, [rows[spec_id] for spec_id in ids], [self._statuses.get(spec_id) for spec_id in ids])
            for key, ids in GROUPS
        ]

    @Property(bool, notify=changed)
    def busy(self) -> bool:
        return self._bridge is not None

    @Property(bool, notify=status_changed)
    def cancellable(self) -> bool:
        return self._cancellable

    @Property(bool, notify=status_changed)
    def dismissable(self) -> bool:
        """The bar only waits to be read: Done closes it."""
        return self._message != "" and not self._under_way

    @Property(str, notify=status_changed)
    def message(self) -> str:
        """What the bar above the list says; empty, the bar is closed. A check says nothing here: its cards do."""
        return self._message

    @Property(str, notify=status_changed)
    def tone(self) -> str:
        return self._tone

    @Property(float, notify=status_changed)
    def progress(self) -> float:
        return self._progress

    @Property("QVariantMap", notify=changed)
    def question(self) -> dict[str, Any]:
        """The download or installer question waiting for a yes or no; empty when there is none."""
        return self._question

    @Property(str, notify=changed)
    def focus(self) -> str:
        """The program whose row a "Get it" opened the section on."""
        return self._focus

    @property
    def statuses(self) -> dict[str, DependencyStatus]:
        return dict(self._statuses)

    def follow_servers(self, answering: tuple[str, ...]) -> None:
        """The AI servers' cards follow the servers' last answers, so a server started or stopped since the section
        checked them reads as it is. No program is run for it: asking Ollama's command may start its app."""
        moved: dict[str, DependencyStatus] = {}
        for spec_id in SERVERS:
            status = self._statuses.get(spec_id)
            if status is None:
                continue
            if spec_id in answering and status.state in (State.STOPPED, State.MISSING):
                moved[spec_id] = replace(status, state=State.FOUND)
            elif spec_id not in answering and status.state in (State.FOUND, State.OUTDATED):
                moved[spec_id] = replace(status, state=State.STOPPED if status.path is not None else State.MISSING)
        if moved:
            self._statuses.update(moved)
            self.changed.emit()

    # Opening and closing

    @Slot(str)
    def show(self, spec_id: str = "") -> None:
        """The section opened (on `spec_id`'s row, from a "Get it"): check every program until a check came back."""
        self._focus = spec_id
        self._closed = False
        self.changed.emit()
        if not self._statuses and not self.busy:
            self.check_all()
        elif not self.busy:
            self._ask_refused()

    @Slot()
    def stop(self) -> None:
        """Settings closed: a download stops (its job removes its own staging folder), a bar that was there to read
        closes and a question waiting for an answer is a no. A check goes on, so the rows are there next time, and so
        does a removal, whose bar is there again while it lasts."""
        self._closed = True
        self.cancel()
        self.dismiss()
        self.answer(False)

    # Actions

    @Slot()
    def check_all(self) -> None:
        if self.busy:
            return
        self._checking = frozenset(SPEC_BY_ID)
        self._start(tr("prefs.programs.title"), "", lambda _: service.check_all(self._cancel), self._on_checked)

    @Slot(str)
    def locate(self, spec_id: str) -> None:
        spec = SPEC_BY_ID.get(spec_id)
        if spec is None or self.busy:
            return
        name = tr(spec.name_key)
        chosen, _ = QFileDialog.getOpenFileName(
            None,
            tr("dependencies.locate_title", name=name),
            "",
            tr("dependencies.locate_filter", name=name, pattern=file_name(spec.executables[0])),
        )
        if chosen:
            self.locate_at(spec_id, Path(chosen))

    def locate_at(self, spec_id: str, path: Path) -> None:
        service.set_user_path(spec_id, path)
        self._check_one(SPEC_BY_ID[spec_id])

    @Slot(str)
    def forget(self, spec_id: str) -> None:
        spec = SPEC_BY_ID.get(spec_id)
        if spec is not None and not self.busy:
            service.set_user_path(spec_id, None)
            self._check_one(spec)

    @Slot(str)
    def open_page(self, spec_id: str) -> None:
        spec = SPEC_BY_ID.get(spec_id)
        if spec is not None:
            QDesktopServices.openUrl(QUrl(spec.official_url))

    @Slot(str, str)
    def download(self, spec_id: str, variant_id: str = "") -> None:
        spec = SPEC_BY_ID.get(spec_id)
        if spec is None or self.busy:
            return
        name = tr(spec.name_key)
        self._start(
            name,
            tr("dependencies.busy.resolving", name=name),
            lambda _: service.plan_download(spec_id, variant_id or None),
            lambda plan: self._confirm_download(spec, plan),
        )

    @Slot()
    def cancel(self) -> None:
        """Cancel: the download stops and the bar closes at once; the job ends on its own a moment later."""
        if not self._cancellable:
            return
        self._cancel.set()
        self._with_model = None
        self._message = ""
        self._cancellable = self._under_way = False
        self._progress = -1.0
        self.status_changed.emit()

    @Slot()
    def dismiss(self) -> None:
        """Done: what the bar said was read."""
        if self.dismissable:
            self._message = ""
            self.status_changed.emit()

    @Slot(bool)
    def answer(self, yes: bool) -> None:
        """The answer to `question`: a yes goes ahead, a no leaves things as they are."""
        if not self._question:
            return
        if not yes or not self._question.get("ticked", False):
            self._with_model = None
        go, no, on_no = self._answer, self._question.get("no", ""), self._on_no
        self._question = {}
        self._answer = self._on_no = lambda: None
        if yes:
            go()
        else:
            if no:
                self._say(no)
            self.changed.emit()
            on_no()

    @Slot(str)
    def remove(self, spec_id: str) -> None:
        """Remove…: the folder is sized in the background, then the question asks once."""
        spec = SPEC_BY_ID.get(spec_id)
        if spec is None or self.busy or spec_id not in self._own or self._refusal(spec_id):
            return
        name = tr(spec.name_key)
        self._problems.pop(spec_id, None)
        self._start(
            name,
            tr("dependencies.busy.measuring", name=name),
            lambda _: service.removal_facts(spec_id),
            lambda facts: self._confirm_remove(spec, facts),
        )

    @Slot(str)
    def keep(self, spec_id: str) -> None:
        """Keep it: the removal left for the next start is taken back."""
        spec = SPEC_BY_ID.get(spec_id)
        if spec is None or self.busy:
            return
        try:
            service.keep(spec_id)
        except OSError as error:
            self._say(tr("dependencies.failed", name=tr(spec.name_key), error=error), "drop")
            return
        self._refused.pop(spec_id, None)
        self._pending.pop(spec_id, None)
        self._check_one(spec)

    @Slot()
    def open_installed_apps(self) -> None:
        QDesktopServices.openUrl(QUrl(INSTALLED_APPS))

    def take_refused(self, refused: dict[str, Refused]) -> None:
        """What the Recycle Bin did not take at this start: asked about once Programs shows."""
        self._refused = dict(refused)

    # Jobs

    def _start(
        self,
        name: str,
        message: str,
        work: Callable[[Callable[[int, int | None], None]], Any],
        on_done: Callable[[Any], None],
        on_progress: Callable[[int, int | None], None] | None = None,
    ) -> None:
        """Run `work` on a pool thread; `on_done` and `on_progress` are called on the GUI thread. `message` takes the
        place of what the bar said; without one the bar stays as it is."""
        self._cancel.clear()
        self._job_name = name
        self._on_done = on_done
        self._on_progress = on_progress
        bridge = _Bridge()
        self._bridge = bridge
        # Bound methods, not lambdas: Qt then knows the receiver and drops the signal once it is gone.
        bridge.finished.connect(self._finish)
        bridge.failed.connect(self._on_failed)
        bridge.progress.connect(self._report_progress)
        if message:
            self._message, self._tone = message, "muted"
        self._under_way = bool(message)
        self._progress = -1.0
        self._cancellable = on_progress is not None
        self.changed.emit()
        self.status_changed.emit()

        def job() -> None:
            try:
                try:
                    result = work(bridge.progress.emit)
                except Exception as error:  # anything a job raises is shown, never lost on the pool thread
                    bridge.failed.emit(error)
                else:
                    bridge.finished.emit(result)
            except RuntimeError:
                pass  # the application ended before the job: there is no one left to tell

        QThreadPool.globalInstance().start(job)

    def _idle(self) -> None:
        self._bridge = None
        self._cancellable = self._under_way = False
        self._progress = -1.0
        self._removing = ""
        self._checking = frozenset()

    def _finish(self, result: Any) -> None:
        self._idle()
        self._on_done(result)
        self.changed.emit()
        self.status_changed.emit()

    def _report_progress(self, done: int, total: int | None) -> None:
        if self._on_progress is not None and not self._cancel.is_set():
            self._on_progress(done, total)
            self.status_changed.emit()

    def _on_failed(self, error: Exception) -> None:
        # Closing Settings gave up on whatever ran but a removal, so there is nobody to tell.
        given_up = isinstance(error, InstallCancelledError) or (self._closed and not self._removing)
        self._idle()
        self._with_model = None
        self._say("" if given_up else tr("dependencies.failed", name=self._job_name, error=error), "drop")

    def _say(self, text: str, tone: str = "muted") -> None:
        """Said in the bar until Done. What went well after Settings was closed is not: the card says it."""
        self._message, self._tone = "" if self._closed and tone == "add" else text, tone
        self.changed.emit()
        self.status_changed.emit()

    def _show(self, statuses: dict[str, DependencyStatus]) -> None:
        self._statuses.update(statuses)
        self._own = {spec.id for spec in SPECS if service.removable(spec.id)}
        self._pending = {
            spec_id: tr(
                "dependencies.remove.pending_refused" if service.held(spec_id) else "dependencies.remove.pending"
            )
            for spec_id in service.pending_removals()
        }
        self.statuses_changed.emit()
        self.changed.emit()

    def _on_checked(self, statuses: dict[str, DependencyStatus]) -> None:
        self._problems.clear()
        self._show(statuses)
        self._ask_refused()

    def _check_one(self, spec: DependencySpec) -> None:
        self._checking = frozenset({spec.id})
        self._start(
            tr(spec.name_key),
            "",
            lambda _: service.check(spec, self._cancel),
            lambda status: self._show({spec.id: status}),
        )

    def _ask(
        self,
        title: str,
        text: str,
        no: str,
        go: Callable[[], None],
        yes_text: str = "",
        danger: bool = False,
        on_no: Callable[[], None] | None = None,
    ) -> None:
        """`no` is said after a no; `yes_text` names the yes button where the plain one does not fit."""
        self._question = {"title": title, "text": text, "no": no, "yes_text": yes_text, "danger": danger}
        self._answer = go
        self._on_no = on_no or (lambda: None)
        self.changed.emit()

    # Removing

    def _refusal(self, spec_id: str) -> str:
        """Why Remove is held back now: the app's llama.cpp server runs, or a job does."""
        if spec_id == LLAMA_CPP and self.server_running():
            return tr("dependencies.remove.server")
        return tr("dependencies.remove.job") if self.job_running() else ""

    def _confirm_remove(self, spec: DependencySpec, facts: service.RemovalFacts) -> None:
        self._message = ""
        if self._closed:
            return  # closing Settings was a no
        name = tr(spec.name_key)
        if facts.then is not None:
            after = tr(f"dependencies.remove.then.{facts.then.value}")
        else:
            after = tr("dependencies.remove.off", features=_features(spec))
        self._ask(
            tr("dependencies.remove.title", name=name),
            tr("dependencies.remove.text", size=_megabytes(facts.size), after=after),
            "",
            lambda: self._remove_now(spec, facts.size),
            tr("dependencies.remove.yes"),
            danger=True,
        )

    def _remove_now(self, spec: DependencySpec, size: int) -> None:
        """The yes: checked again and moved aside in this one step on the window's thread, so no job or server can
        start the program in between; then to the Recycle Bin in the background. A folder in use waits for the next
        start."""
        if refusal := self._refusal(spec.id):
            self._say(refusal, "drop")
            return
        if self.busy:
            return
        name = tr(spec.name_key)
        try:
            moved = service.hold(spec.id)
        except OSError as error:
            self._say(tr("dependencies.failed", name=name, error=error), "drop")
            return
        if not moved:
            self._show({})
            return
        self._removing = spec.id

        def work(_: object) -> tuple[str, str, DependencyStatus | None]:
            try:
                reason = service.recycle_held(spec.id)
            except OSError as error:
                return "", str(error), service.check(spec, self._cancel)
            return reason, "", None if reason else service.check(spec, self._cancel)

        self._start(
            name,
            tr("dependencies.busy.removing", name=name),
            work,
            lambda result: self._on_recycled(spec, size, *result),
        )

    def _on_recycled(
        self, spec: DependencySpec, size: int, reason: str, error: str, status: DependencyStatus | None
    ) -> None:
        if reason:
            self._message = ""
            self._ask_delete(spec, size, reason, lambda: self._put_back(spec))
            return
        if status is not None:
            self._show({spec.id: status})
        name = tr(spec.name_key)
        if error:
            self._say(tr("dependencies.failed", name=name, error=error), "drop")
        else:
            self._say(tr("dependencies.removed", name=name), "add")

    def _ask_delete(self, spec: DependencySpec, size: int, reason: str, on_no: Callable[[], None]) -> None:
        """Asked only where the Recycle Bin cannot take the folder; never done without this question."""
        name = tr(spec.name_key)
        self._ask(
            tr("dependencies.delete.title", name=name),
            tr("dependencies.delete.text", size=_megabytes(size), reason=reason),
            "",
            lambda: self._delete(spec),
            tr("dependencies.delete.yes"),
            danger=True,
            on_no=on_no,
        )

    def _ask_refused(self) -> None:
        """One removal the Recycle Bin refused at this start, asked about now that Programs shows; a no leaves it for
        the next start."""
        if self._question or self.busy or not self._refused:
            return
        spec_id, refused = next(iter(self._refused.items()))
        del self._refused[spec_id]
        self._ask_delete(SPEC_BY_ID[spec_id], refused.size, refused.reason, lambda: None)

    def _put_back(self, spec: DependencySpec) -> None:
        if service.put_back(spec.id):
            self._check_one(spec)
        else:
            self._say(tr("dependencies.not_put_back", name=tr(spec.name_key)), "drop")

    def _delete(self, spec: DependencySpec) -> None:
        if self.busy:
            return
        name = tr(spec.name_key)
        self._removing = spec.id

        def work(_: object) -> tuple[str, DependencyStatus]:
            try:
                service.delete_held(spec.id)
            except OSError as error:
                return str(error), service.check(spec, self._cancel)
            return "", service.check(spec, self._cancel)

        self._start(
            name, tr("dependencies.busy.deleting", name=name), work, lambda result: self._on_deleted(spec, *result)
        )

    def _on_deleted(self, spec: DependencySpec, error: str, status: DependencyStatus) -> None:
        self._show({spec.id: status})
        name = tr(spec.name_key)
        if error:
            # What is left is back at its place: a download replaces it.
            self._problems[spec.id] = tr("dependencies.delete.failed", error=error)
            self._say(tr("dependencies.failed", name=name, error=error), "drop")
        else:
            self._say(tr("dependencies.deleted", name=name), "add")

    def _confirm_download(self, spec: DependencySpec, plan: DownloadPlan) -> None:
        self._message = ""
        if self._closed:
            return  # closing Settings was a no
        name = tr(spec.name_key)
        hosts = list(dict.fromkeys(urlsplit(asset.url).hostname or "" for asset in plan.assets))
        host = (
            tr("common.list_and", list=tr("common.list_separator").join(hosts[:-1]), last=hosts[-1])
            if len(hosts) > 1
            else hosts[0]
        )
        size = plan.total_size
        values = {"name": name, "version": plan.version, "host": host}
        if plan.variant.archive is Archive.INSTALLER:
            text = tr("dependencies.confirm_installer", size=_megabytes(size or 0), **values)
        elif size is None:
            text = tr("dependencies.confirm_download_unknown", **values)
        elif not plan.version:
            text = tr("dependencies.confirm_download_plain", size=_megabytes(size), **values)
        else:
            text = tr("dependencies.confirm_download", size=_megabytes(size), **values)
        self._ask(tr("dependencies.confirm_title", name=name), text, "", lambda: self._fetch(spec, plan))
        if spec.id == LLAMA_CPP:
            self._offer_model()

    def _offer_model(self) -> None:
        """llama.cpp's question also offers the model it needs, ticked: only where no file of the user's own is chosen
        and the chosen app model is not downloaded yet. With too little space for it, the question says so instead."""
        self._with_model = None
        model = app_models.missing(load_settings().value.llama_model_file)
        if model is None:
            return
        needed = app_models.still_needed(model)
        if app_models.free_space() < needed:
            extra = tr("dependencies.model_no_space", model=model_title(model), size=gigabytes(needed))
            self._question = self._question | {"text": f"{self._question['text']} {extra}"}
            self.changed.emit()
            return
        self._with_model = model
        self._question = self._question | {
            "tick": tr("dependencies.with_model", model=model_title(model), size=gigabytes(needed)),
            "ticked": True,
        }
        self.changed.emit()

    @Slot(bool)
    def set_tick(self, on: bool) -> None:
        """The model's tick in llama.cpp's download question."""
        if "tick" in self._question:
            self._question = self._question | {"ticked": on}
            self.changed.emit()

    def _fetch(self, spec: DependencySpec, plan: DownloadPlan) -> None:
        name = tr(spec.name_key)

        def report(done: int, total: int | None) -> None:
            if total:
                self._progress = done / total
                self._message = tr(
                    "dependencies.busy.downloading_of", name=name, done=_megabytes(done), total=_megabytes(total)
                )
            else:
                self._message = tr("dependencies.busy.downloading", name=name, done=_megabytes(done))

        start = tr("dependencies.busy.downloading", name=name, done=_megabytes(0))
        if plan.variant.archive is Archive.INSTALLER:
            self._start(
                name,
                start,
                lambda emit: service.download_installer(plan, emit, self._cancel),
                lambda path: self._offer_installer(spec, path),
                report,
            )
        else:
            self._start(
                name,
                start,
                lambda emit: service.install(plan, emit, self._cancel),
                lambda status: self._on_installed(spec, status),
                report,
            )

    def _on_installed(self, spec: DependencySpec, status: DependencyStatus) -> None:
        self._problems.pop(spec.id, None)
        self._refused.pop(spec.id, None)
        self._show({spec.id: status})
        model, self._with_model = self._with_model, None
        if spec.id == LLAMA_CPP and model is not None:
            # Its own download, which a failure leaves llama.cpp installed by; nothing starts by itself here.
            self.model_asked.emit(model)
        key = "dependencies.installed" if status.version else "dependencies.installed_plain"
        self._say(tr(key, name=tr(spec.name_key), version=status.version or ""), "add")

    def _offer_installer(self, spec: DependencySpec, path: Path) -> None:
        name = tr(spec.name_key)
        self._message = ""
        if self._cancel.is_set():
            return  # cancelled just as the download ended

        def start() -> None:
            try:
                service.start_installer(path)
            except ProcessError as error:
                self._say(tr("dependencies.failed", name=name, error=error), "drop")
                return
            self._say(tr("dependencies.installer_started"))

        kept = tr("dependencies.installer_kept", path=path)
        self._ask(tr("dependencies.start_installer_title"), tr("dependencies.start_installer", name=name), kept, start)
