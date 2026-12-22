"""The llama.cpp server on the AI models page, and the Start offered wherever the window says it is not running.

Starting runs on a pool thread, since finding the program and loading a model take from seconds to minutes; the page
reads the server's state on the window's thread meanwhile. Start is only ever a click: nothing here starts the server
by itself, and Ollama is never started or stopped.

The model is one the app brings (downloaded on a yes, then started) or a file of the user's own. A download runs on a
thread of its own that the app does not wait for when it closes: a closed window keeps the part, and the next
download goes on from it.
"""

from __future__ import annotations

import contextlib
import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from PySide6.QtCore import Property, QObject, Signal, Slot
from PySide6.QtWidgets import QFileDialog

from showrunner.app.ai import AI, SERVER, LlamaServer, ServerState, ServerStatus
from showrunner.app.ai import models as app_models
from showrunner.app.dependencies.service import program_file
from showrunner.app.library.loader import BackgroundJob
from showrunner.app.settings.app_settings import load_settings, save_settings
from showrunner.tools.ai.llamacpp import PORTS
from showrunner.tools.ai.models import APP_MODELS, AppModel
from showrunner.tools.dependencies.install import DigestMismatchError, InstallCancelledError, InstallError
from showrunner.ui.i18n.catalog import tr

_log = logging.getLogger(__name__)

LLAMA_CPP = "llama_cpp"
OWN_FILE = "own"  # the menu's Another file… row
_TONE = {
    "running": "add",
    "outside": "add",
    "starting": "change",
    "downloading": "change",
    "failed": "drop",
    "download_failed": "drop",
}
_GB = 1_000_000_000
# How often a download's amount is passed to the window; every block would queue thousands of repaints.
_PROGRESS_SECONDS = 0.2


def gigabytes(size: int) -> str:
    """ "6.2 GB", as the board and the model menu say sizes."""
    return tr("common.size_gb", value=f"{size / _GB:.1f}")


def model_title(model: AppModel) -> str:
    return tr(f"prefs.ai.app_model.{model.id}")


def file_title(model_file: str) -> str:
    """A model file the server loads, as the window names it: the app model's own name where the app brought it, else
    the file's name without its extension."""
    path = Path(model_file)
    known = app_models.app_model(path)
    return model_title(known) if known is not None else path.stem


@dataclass(frozen=True, slots=True)
class Downloading:
    """A download of an app model under way: how far it is, and whether the server starts when it is done."""

    model: AppModel
    done: int = 0
    then_start: bool = True


def chosen(server: ServerStatus, installed: bool | None, downloading: bool = False) -> bool:
    """Whether the window speaks of llama.cpp: while the app's own server starts or runs, or its model downloads;
    where it is the backend picked in Settings, even while another answers and is used meanwhile; and with none
    picked, while it is the backend in use, or while none answers and its program is found here, so no one is offered
    a Start for a program that is not there."""
    if server.state in (ServerState.STARTING, ServerState.RUNNING) or downloading:
        return True
    if preferred := AI.preferred():
        return preferred == LLAMA_CPP
    status = AI.status()
    if status is not None and status.running:
        return AI.backend.name == LLAMA_CPP
    return installed is True


def server_line(
    server: ServerStatus,
    installed: bool | None,
    model_file: str,
    downloading: Downloading | None = None,
    problem: str = "",
    failure: str = "",
) -> dict[str, Any]:
    """The Server line of the AI models page: its state, what it says beside the state, and which buttons it has.
    `problem` is why a download cannot begin (too little space); `failure` why the last one did not end well."""
    name = tr(f"dependency.{LLAMA_CPP}")
    line: dict[str, Any] = {
        "detail": "",
        "start": False,
        "start_text": tr("prefs.ai.server.start"),
        "stop": False,
        "get": False,
        "cancel": False,
        "progress": -1.0,
    }
    if server.state is ServerState.RUNNING:
        key, note = "running", tr("prefs.ai.server.note.running", port=server.port)
        line["stop"] = True
    elif server.state is ServerState.STARTING:
        key, note = "starting", tr("prefs.ai.server.note.starting", model=file_title(server.model))
        line["stop"] = True
    elif downloading is not None:
        total = downloading.model.file.size
        key = "downloading"
        note = tr("prefs.ai.server.note.downloading", done=f"{downloading.done / _GB:.1f}", total=gigabytes(total))
        line["cancel"], line["progress"] = True, downloading.done / total
    elif LLAMA_CPP in AI.answering():
        key, note = "outside", tr("prefs.ai.server.note.outside", port=_llama_port())
    elif installed is None:
        key, note = "checking", ""
    elif not installed:
        key, note = "missing", tr("prefs.ai.server.note.missing", name=name)
        line["get"] = True
    else:
        line["start"] = True
        missing = app_models.missing(model_file)
        if missing is not None:
            line["start_text"] = tr("prefs.ai.server.download_start")
        if failure:
            key, note = "download_failed", failure
        elif server.state is ServerState.FAILED:
            # The server's own line is shown as it printed it; the app's own reason is a note.
            key, note = "failed", tr("prefs.ai.server.ports_taken", ports=_ports()) if server.ports_taken else ""
            line["detail"] = "" if server.ports_taken else server.detail
        elif problem:
            key, note = "stopped", problem
        elif missing is not None:
            key, note = "stopped", ""
        else:
            key, note = "stopped", tr("prefs.ai.server.note.stopped", first=PORTS[0], second=PORTS[1])
    return line | {
        "key": key,
        "state": tr(f"prefs.ai.server.state.{key}"),
        "tone": _TONE.get(key, "faint"),
        "note": note,
    }


def model_row(model_file: str) -> dict[str, Any]:
    """The Model file row: the menu's rows, the one chosen, and the line under it (not downloaded yet, or the folder of
    the user's own file)."""
    path = app_models.chosen_path(model_file)
    current = app_models.app_model(path)
    rows = [
        {
            "key": model.id,
            "name": model_title(model),
            "size": gigabytes(model.file.size),
            "line": tr(f"prefs.ai.app_model.{model.id}.line"),
            "checked": model is current,
        }
        for model in APP_MODELS
    ]
    if current is None:
        text, note, mono = path.name, str(path.parent), True
    else:
        text, mono = model_title(current), False
        note = "" if path.is_file() else tr("prefs.ai.model_file.not_downloaded", size=gigabytes(current.file.size))
    return {"models": rows, "own": current is None, "text": text, "note": note, "note_mono": mono}


def _llama_port() -> int:
    """The port llama.cpp last answered on."""
    return next(backend.port for backend in AI.backends if backend.name == LLAMA_CPP)


def _ports() -> str:
    *rest, last = (str(port) for port in PORTS)
    return tr("common.list_and", list=tr("common.list_separator").join(rest), last=last) if rest else last


class LlamaServerView(QObject):
    """`app.settings.server`. `open_page` opens Settings on the AI models page; `ask_ai` asks the AI servers again;
    `ended` tells the window the app's own server has ended, so it no longer counts on that server's last answer."""

    changed = Signal()
    _ended = Signal()  # the app's own server ended by itself; emitted on the thread that saw it end
    _progress = Signal(int)  # bytes of the model held so far; emitted on the download's thread
    _downloaded = Signal(object)  # the file, or the error the download ended with; emitted on its thread

    def __init__(
        self,
        open_page: Callable[[], None],
        ask_ai: Callable[[], None],
        ended: Callable[[], None] = lambda: None,
        server: LlamaServer = SERVER,
        find: Callable[[], Path | None] | None = None,
        download: Callable[..., Path] = app_models.download,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.server = server
        self._open_page = open_page
        self._ask_ai = ask_ai
        self._ended_now = ended
        self._find = find or (lambda: program_file(LLAMA_CPP))
        self._fetch = download
        self._installed: bool | None = None  # whether llama.cpp's program is found here; None until checked
        self._looking = False
        self._asked = False  # a Start was clicked and its job has not ended yet
        self._downloading: Downloading | None = None
        self._cancel = threading.Event()
        self._pause = threading.Event()
        self._question: dict[str, Any] = {}
        self._then_start = True  # what the question's yes does once the file is there
        self._problem = ""
        self._failure = ""
        self._ended.connect(self._on_ended)
        self._progress.connect(self._on_progress)
        self._downloaded.connect(self._on_downloaded)
        server.on_end = self._ended.emit

    # What the views read

    @Property("QVariantMap", notify=changed)
    def state(self) -> dict[str, Any]:
        """The Server block of the AI models page; `shown` is false where the page speaks of another backend."""
        status = self._status()
        model_file = load_settings().value.llama_model_file
        line = server_line(status, self._installed, model_file, self._downloading, self._problem, self._failure)
        return line | {
            "shown": chosen(status, self._installed, self._downloading is not None),
            "model": model_row(model_file),
        }

    @Property(str, notify=changed)
    def offer(self) -> str:
        """The Start beside "not running" elsewhere in the window; empty where none is offered."""
        if self._downloading is not None:
            return ""
        return offer(self._status(), self._installed)

    @Property(str, notify=changed)
    def downloading(self) -> str:
        """ "Qwen3.5 9B is downloading, 2.1 of 6.2 GB", said where "not running" is said; empty while none downloads."""
        if self._downloading is None:
            return ""
        model = self._downloading.model
        return tr(
            "prefs.ai.server.downloading_elsewhere",
            model=model_title(model),
            done=f"{self._downloading.done / _GB:.1f}",
            total=gigabytes(model.file.size),
        )

    @Property("QVariantMap", notify=changed)
    def question(self) -> dict[str, Any]:
        """The download question, or why a download cannot begin, waiting for an answer; empty when there is none."""
        return self._question

    # Actions

    @Slot()
    def check(self) -> None:
        """Find llama.cpp's program again in the background, for the page and the offers."""
        if self._looking:
            return
        self._looking = True
        job = BackgroundJob(self._find)
        job.finished.connect(self._on_found)
        job.failed.connect(self._on_find_failed)
        job.start()

    def take_status(self, found: bool) -> None:
        """What a check of the programs found, so the page need not look again."""
        if found != self._installed:
            self._installed = found
            self.changed.emit()

    @Slot()
    def start(self) -> None:
        """Start the server with the model chosen in Settings; where that is an app model not downloaded yet, ask to
        download it first. Without the program, open the AI models page instead."""
        if self._installed is False:
            self._open_page()
            return
        if self._asked or self._downloading is not None:
            return
        if self._status().state in (ServerState.STARTING, ServerState.RUNNING):
            return
        model_file = load_settings().value.llama_model_file
        if (missing := app_models.missing(model_file)) is not None:
            self.ask_download(missing, then_start=True)
            return
        self._failure = self._problem = ""
        self._asked = True
        self.changed.emit()
        job = BackgroundJob(partial(self._start, app_models.chosen_path(model_file)))
        job.finished.connect(self._on_started)
        job.failed.connect(self._on_start_failed)
        job.start()

    def ask_download(self, model: AppModel, then_start: bool) -> None:
        """Ask once, with the size, the host and the folder; with too little space, say so instead."""
        needed, free = app_models.still_needed(model), app_models.free_space()
        name = model_title(model)
        if free < needed:
            self._problem = tr("prefs.ai.server.no_space", model=name, needed=gigabytes(needed), free=gigabytes(free))
            self._question = {
                "title": tr("prefs.ai.server.no_space.title"),
                "text": self._problem,
                "yes": "",
                "no": tr("prefs.ai.server.close"),
                "model": "",
            }
        else:
            self._problem = ""
            key = "prefs.ai.server.ask.start" if then_start else "prefs.ai.server.ask.only"
            self._question = {
                "title": tr("prefs.ai.server.ask.title", model=name),
                "text": tr(key, size=gigabytes(needed), host=urlsplit(model.file.url).hostname or ""),
                "yes": tr("prefs.ai.server.ask.yes"),
                "no": tr("common.cancel"),
                "model": model.id,
            }
        self._then_start = then_start
        self.changed.emit()

    @Slot(bool)
    def answer(self, yes: bool) -> None:
        """The answer to `question`: a yes downloads the model (and starts the server, where Start asked)."""
        model = next((m for m in APP_MODELS if m.id == self._question.get("model")), None)
        self._question = {}
        self.changed.emit()
        if yes and model is not None:
            self.download(model, self._then_start)

    def download(self, model: AppModel, then_start: bool) -> None:
        """Download `model` on a thread of its own, going on from a kept part; the user said yes already."""
        if self._downloading is not None:
            return
        self._cancel, self._pause = threading.Event(), threading.Event()
        # From the part an earlier download kept, so the bar does not start at nothing.
        self._downloading = Downloading(model, model.file.size - app_models.still_needed(model), then_start)
        self._failure = self._problem = ""
        self.changed.emit()
        threading.Thread(target=self._download, args=(model, self._cancel, self._pause), daemon=True).start()

    @Slot()
    def cancel_download(self) -> None:
        """Cancel: the download stops and its part is deleted."""
        self._cancel.set()

    @Slot()
    def stop(self) -> None:
        self._asked = False
        self.server.stop()
        self._ended_now()
        self.changed.emit()
        self._ask_ai()

    def close(self) -> None:
        """The window closes: a download stops where it is and keeps its part; the app's own server stops."""
        self._pause.set()
        self.server.close()

    @Slot(str)
    def pick_model(self, key: str) -> None:
        """A row of the Model file menu: an app model by its id, or Another file… for a file of the user's own."""
        if key == OWN_FILE:
            self.choose_model()
            return
        model = next((m for m in APP_MODELS if m.id == key), None)
        if model is not None:
            self.set_model_file(str(app_models.model_path(model)))

    @Slot()
    def choose_model(self) -> None:
        current = load_settings().value.llama_model_file
        chosen_file, _ = QFileDialog.getOpenFileName(
            None,
            tr("prefs.ai.server.choose_title"),
            str(Path(current).parent) if current else "",
            tr("prefs.ai.server.filter"),
        )
        if chosen_file:
            self.set_model_file(chosen_file)

    def set_model_file(self, path: str) -> None:
        try:
            save_settings(replace(load_settings().value, llama_model_file=path))
        except OSError:
            _log.exception("Could not save the settings")
        self._problem = self._failure = ""
        self.changed.emit()

    def status(self) -> ServerStatus:
        """The app's own server as the page shows it: starting from the click on."""
        return self._status()

    def downloading_model(self) -> AppModel | None:
        return self._downloading.model if self._downloading is not None else None

    # Inside

    def _status(self) -> ServerStatus:
        status = self.server.status()
        if self._asked and status.state in (ServerState.STOPPED, ServerState.FAILED):
            # Clicked, and the job has not reached the server yet: starting already, as far as anyone can tell.
            path = app_models.chosen_path(load_settings().value.llama_model_file)
            return ServerStatus(ServerState.STARTING, model=str(path))
        heard = LLAMA_CPP in AI.answering() and _llama_port() == status.port
        if status.state is ServerState.RUNNING and LLAMA_CPP not in AI.answering():
            # Loaded, but the AI watch has not heard it yet, so nothing else uses it: still starting, for everyone.
            return replace(status, state=ServerState.STARTING)
        if status.state is ServerState.STARTING and status.port and heard:
            # The AI watch heard it on its own port before its loading wait saw it: it runs, for everyone.
            return replace(status, state=ServerState.RUNNING)
        return status

    def _start(self, model: Path) -> ServerStatus | None:
        """On a pool thread: None where the program is not found."""
        executable = self._find()
        if executable is None or not self._asked:
            return None
        return self.server.start(executable, model)

    def _download(self, model: AppModel, cancel: threading.Event, pause: threading.Event) -> None:
        """On the download's own thread. Every signal may find the window gone; nothing is left to tell then."""
        last = 0.0

        def progress(done: int, _total: int | None) -> None:
            nonlocal last
            now = time.monotonic()
            if now - last >= _PROGRESS_SECONDS:
                last = now
                with contextlib.suppress(RuntimeError):  # the window closed meanwhile; the download stops at the pause
                    self._progress.emit(done)

        try:
            result: object = self._fetch(model, progress, cancel, pause)
        except Exception as error:  # every way a download ends is told to the page, never lost on its thread
            result = error
        with contextlib.suppress(RuntimeError):  # the window closed meanwhile
            self._downloaded.emit(result)

    def _on_progress(self, done: int) -> None:
        if self._downloading is not None:
            self._downloading = replace(self._downloading, done=done)
            self.changed.emit()

    def _on_downloaded(self, result: object) -> None:
        downloaded, self._downloading = self._downloading, None
        if isinstance(result, InstallCancelledError):
            self._failure = ""
        elif isinstance(result, DigestMismatchError):
            self._failure = tr("prefs.ai.server.download.mismatch")
        elif isinstance(result, (InstallError, OSError)):
            self._failure = tr("prefs.ai.server.download.broken", error=result)
        elif isinstance(result, Exception):
            _log.error("Downloading the model failed: %s", result)
            self._failure = tr("prefs.ai.server.download.broken", error=result)
        self.changed.emit()
        if not isinstance(result, Path) or downloaded is None or not downloaded.then_start:
            return
        # Another model chosen meanwhile: the file just stays in the models folder, and nothing is asked or started.
        if app_models.app_model(app_models.chosen_path(load_settings().value.llama_model_file)) is downloaded.model:
            self.start()

    def _on_started(self, status: ServerStatus | None) -> None:
        stopped = not self._asked
        self._asked = False
        if status is None and not stopped:
            self._installed = False
            self._open_page()
        self.changed.emit()
        self._ask_ai()

    def _on_start_failed(self, error: Exception) -> None:
        self._asked = False
        _log.error("Starting the llama.cpp server failed: %s", error)
        self.changed.emit()

    def _on_ended(self) -> None:
        """The app's own server ended by itself: the page says so now, and the AI servers are asked again."""
        self._ended_now()
        self.changed.emit()
        self._ask_ai()

    def _on_found(self, path: Path | None) -> None:
        self._looking = False
        self.take_status(path is not None)

    def _on_find_failed(self, error: Exception) -> None:
        self._looking = False
        _log.error("Looking for llama.cpp failed: %s", error)


def offer(server: ServerStatus, installed: bool | None) -> str:
    """Start beside a "not running" that speaks of llama.cpp; empty while a server answers or the app's server
    starts, and where llama.cpp is not the one named or not found. With the chosen model not downloaded yet, Start
    asks first."""
    status = AI.status()
    if status is not None and status.running:
        return ""
    if not installed or server.state in (ServerState.STARTING, ServerState.RUNNING) or not chosen(server, installed):
        return ""
    return tr("prefs.ai.server.start")
