"""Settings → Programs: every external program with its status, and the ways to locate, download or look it up.

Checks and downloads run on a pool thread; their results come back through a bridge's signals, which Qt delivers on
the GUI thread, so the window keeps painting and Cancel stays live. A download is confirmed first, and an installer
is started only after a second yes; both questions are QML popups over `question`.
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
from showrunner.tools.dependencies.detect import DependencyStatus, State, file_name
from showrunner.tools.dependencies.install import OTHER_SYSTEM, DownloadPlan, InstallCancelledError, system_tag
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
    ("speech", ("silero", "meaning", "speech")),
    ("ai", ("ollama", "llama_cpp")),
)
# Counted as found in a group's heading: installed, whether or not its server runs.
_PRESENT = frozenset({State.FOUND, State.STOPPED})
# The programs whose state is whether their server answers.
SERVERS = ("ollama", "llama_cpp")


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
        "checking": status is None,
        "details": details,
        "unlocks": tr(
            "dependencies.unlocks",
            features=tr("common.list_separator").join(tr(f"feature.{feature.value}") for feature in spec.features),
        ),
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
    status_changed = Signal()  # the message line and the progress, which move on every downloaded block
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
        self._question: dict[str, Any] = {}
        self._answer: Callable[[], None] = lambda: None
        self._focus = ""
        # The model ticked in llama.cpp's download question, downloaded once the program is installed.
        self._with_model: AppModel | None = None

    # What the section reads

    @Property(list, notify=changed)
    def rows(self) -> list[dict[str, Any]]:
        return [row(spec, self._statuses.get(spec.id), service.user_path(spec.id) is not None) for spec in SPECS]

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

    @Property(str, notify=status_changed)
    def message(self) -> str:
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
        self.changed.emit()
        if not self._statuses and not self.busy:
            self.check_all()

    @Slot()
    def stop(self) -> None:
        """Settings closed: a download stops (its job removes its own staging folder) and a question waiting for an
        answer is a no. A check goes on, so the rows are there next time."""
        if self._cancellable:
            self._cancel.set()
        self.answer(False)

    # Actions

    @Slot()
    def check_all(self) -> None:
        if self.busy:
            return
        self._start(
            tr("prefs.programs.title"),
            tr("dependencies.busy.checking"),
            lambda _: service.check_all(self._cancel),
            self._on_checked,
        )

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
        self._say("")
        self._start(
            name,
            tr("dependencies.busy.resolving", name=name),
            lambda _: service.plan_download(spec_id, variant_id or None),
            lambda plan: self._confirm_download(spec, plan),
        )

    @Slot()
    def cancel(self) -> None:
        self._cancel.set()

    @Slot(bool)
    def answer(self, yes: bool) -> None:
        """The answer to `question`: a yes goes ahead, a no leaves things as they are."""
        if not self._question:
            return
        if not yes or not self._question.get("ticked", False):
            self._with_model = None
        go, no = self._answer, self._question.get("no", "")
        self._question = {}
        self._answer = lambda: None
        if yes:
            go()
        else:
            self._say(no)

    # Jobs

    def _start(
        self,
        name: str,
        message: str,
        work: Callable[[Callable[[int, int | None], None]], Any],
        on_done: Callable[[Any], None],
        on_progress: Callable[[int, int | None], None] | None = None,
    ) -> None:
        """Run `work` on a pool thread; `on_done` and `on_progress` are called on the GUI thread."""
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
        self._message, self._tone = message, "muted"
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
        self._cancellable = False
        self._progress = -1.0

    def _finish(self, result: Any) -> None:
        self._idle()
        self._on_done(result)
        self.changed.emit()
        self.status_changed.emit()

    def _report_progress(self, done: int, total: int | None) -> None:
        if self._on_progress is not None:
            self._on_progress(done, total)
            self.status_changed.emit()

    def _on_failed(self, error: Exception) -> None:
        self._idle()
        self._with_model = None
        if isinstance(error, InstallCancelledError):
            self._say(tr("dependencies.cancelled"))
        else:
            self._say(tr("dependencies.failed", name=self._job_name, error=error), "drop")

    def _say(self, text: str, tone: str = "muted") -> None:
        self._message, self._tone = text, tone
        self.changed.emit()
        self.status_changed.emit()

    def _show(self, statuses: dict[str, DependencyStatus]) -> None:
        self._statuses.update(statuses)
        self.statuses_changed.emit()
        self.changed.emit()

    def _on_checked(self, statuses: dict[str, DependencyStatus]) -> None:
        self._message = ""
        self._show(statuses)

    def _check_one(self, spec: DependencySpec) -> None:
        self._start(
            tr(spec.name_key),
            tr("dependencies.busy.checking"),
            lambda _: service.check(spec, self._cancel),
            lambda status: self._on_one(spec, status),
        )

    def _on_one(self, spec: DependencySpec, status: DependencyStatus) -> None:
        self._message = ""
        self._show({spec.id: status})

    def _ask(self, title: str, text: str, no: str, go: Callable[[], None]) -> None:
        self._question = {"title": title, "text": text, "no": no}
        self._answer = go
        self.changed.emit()

    def _confirm_download(self, spec: DependencySpec, plan: DownloadPlan) -> None:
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
        self._message = ""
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

        def start() -> None:
            try:
                service.start_installer(path)
            except ProcessError as error:
                self._say(tr("dependencies.failed", name=name, error=error), "drop")
                return
            self._say(tr("dependencies.installer_started"))

        kept = tr("dependencies.installer_kept", path=path)
        self._ask(tr("dependencies.start_installer_title"), tr("dependencies.start_installer", name=name), kept, start)
