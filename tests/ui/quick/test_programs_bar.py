"""The bar above the programs: what a download or a removal is doing and what came of it, until Done; closed at once by
Cancel and by closing Settings; never there for a check, which the cards show; and in place while the list scrolls."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from PySide6.QtCore import QObject, QPointF, Qt
from PySide6.QtQuick import QQuickItem
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from pytestqt.qtbot import QtBot

from showrunner.app.dependencies import service
from showrunner.app.storage.paths import tools_dir
from showrunner.tools.dependencies.detect import DependencyStatus, Location, State
from showrunner.tools.dependencies.install import Asset, DownloadPlan, InstallCancelledError, InstallError
from showrunner.tools.dependencies.specs import SPEC_BY_ID, SPECS
from showrunner.ui.quick.programs import Programs
from showrunner.ui.quick.window import WindowController


class Work:
    """Stand-ins for the checks, the download and the Recycle Bin, each held until the test lets it go."""

    def __init__(self) -> None:
        self.found = {spec.id: DependencyStatus(spec.id, State.MISSING) for spec in SPECS}
        self.checks, self.downloads, self.bin = threading.Event(), threading.Event(), threading.Event()
        self.checks.set()
        self.error: Exception | None = None

    def check(self, spec: Any, cancel: threading.Event | None = None) -> DependencyStatus:
        assert self.checks.wait(10)
        return self.found[spec.id]

    def install(self, plan: DownloadPlan, progress: Any, cancel: threading.Event) -> DependencyStatus:
        progress(14_200_000, 24_600_000)
        while not self.downloads.wait(0.01):
            if cancel.is_set():
                raise InstallCancelledError("cancelled")
        if self.error is not None:
            raise self.error
        path = Path("tools") / "lapse.exe"
        self.found["lapse"] = DependencyStatus("lapse", State.FOUND, path, Location.TOOLS, "2.1.0")
        return self.found["lapse"]

    def recycle(self, spec_id: str) -> str:
        assert self.bin.wait(10)
        if self.error is not None:
            raise self.error
        self.found[spec_id] = DependencyStatus(spec_id, State.MISSING)
        return ""


@pytest.fixture
def work(monkeypatch: pytest.MonkeyPatch, data_home: Path) -> Iterator[Work]:
    work = Work()
    asset = Asset("https://example.org/lapse.zip", "lapse.zip", 24_600_000, None)
    plan = DownloadPlan("lapse", SPEC_BY_ID["lapse"].source.variants[0], "2.1.0", (asset,))
    monkeypatch.setattr(service, "check", work.check)
    monkeypatch.setattr(service, "check_all", lambda cancel=None: {s.id: work.check(s) for s in SPECS})
    monkeypatch.setattr(service, "plan_download", lambda spec_id, variant=None: plan)
    monkeypatch.setattr(service, "install", work.install)
    monkeypatch.setattr(service, "removal_facts", lambda spec_id: service.RemovalFacts(1_000_000, None))
    monkeypatch.setattr(service, "hold", lambda spec_id: True)
    monkeypatch.setattr(service, "recycle_held", work.recycle)
    yield work
    for held in (work.checks, work.downloads, work.bin):
        held.set()


def own_lapse(work: Work) -> None:
    folder = tools_dir() / "lapse"
    folder.mkdir(parents=True)
    work.found["lapse"] = DependencyStatus("lapse", State.FOUND, folder / "lapse.exe", Location.TOOLS, "2.1.0")


def shown(qtbot: QtBot) -> Programs:
    programs = Programs()
    programs.show()
    qtbot.waitUntil(lambda: not programs.busy)
    return programs


def downloading(programs: Programs, qtbot: QtBot) -> None:
    programs.download("lapse")
    qtbot.waitUntil(lambda: bool(programs.question))
    programs.answer(True)
    qtbot.waitUntil(lambda: programs.progress > 0)


def removing(programs: Programs, qtbot: QtBot) -> None:
    programs.remove("lapse")
    qtbot.waitUntil(lambda: bool(programs.question))
    programs.answer(True)


def bar(programs: Programs) -> tuple[str, str, bool, bool]:
    return programs.message, programs.tone, programs.cancellable, programs.dismissable


def card(programs: Programs, spec_id: str) -> dict[str, Any]:
    return next(row for row in programs.rows if row["id"] == spec_id)


CLOSED = ""


def test_a_download_says_what_it_does_then_what_came_of_it_until_done(
    qapp: QApplication, qtbot: QtBot, work: Work
) -> None:
    programs = shown(qtbot)
    programs.download("lapse")
    assert bar(programs) == ("Looking up the newest release of LAPSE…", "muted", False, False)
    qtbot.waitUntil(lambda: bool(programs.question))
    assert programs.message == CLOSED  # the question says the rest
    programs.answer(True)
    qtbot.waitUntil(lambda: programs.progress > 0)
    assert bar(programs) == ("Downloading LAPSE: 14.2 MB of 24.6 MB", "muted", True, False)
    programs.dismiss()  # nothing to read yet
    assert programs.message != CLOSED
    work.downloads.set()
    qtbot.waitUntil(lambda: not programs.busy)
    assert bar(programs) == ("LAPSE 2.1.0 is installed.", "add", False, True)
    assert programs.progress < 0
    programs.dismiss()
    assert programs.message == CLOSED


def test_a_failure_stays_until_done_or_until_the_next_download(qapp: QApplication, qtbot: QtBot, work: Work) -> None:
    programs = shown(qtbot)
    work.error = InstallError("the download broke off")
    work.downloads.set()
    programs.download("lapse")
    qtbot.waitUntil(lambda: bool(programs.question))
    programs.answer(True)
    qtbot.waitUntil(lambda: not programs.busy)
    assert bar(programs) == ("LAPSE: the download broke off", "drop", False, True)
    programs.check_all()  # a check has no say in the bar, nor does it take Done away
    assert bar(programs) == ("LAPSE: the download broke off", "drop", False, True)
    qtbot.waitUntil(lambda: not programs.busy)
    assert programs.message == "LAPSE: the download broke off"
    programs.download("lapse")
    assert bar(programs)[:2] == ("Looking up the newest release of LAPSE…", "muted")
    qtbot.waitUntil(lambda: bool(programs.question))


def test_a_check_shows_on_its_cards_and_never_in_the_bar(qapp: QApplication, qtbot: QtBot, work: Work) -> None:
    own_lapse(work)
    programs = Programs()
    said: list[str] = []
    programs.status_changed.connect(lambda: said.append(programs.message))
    programs.show()
    qtbot.waitUntil(lambda: not programs.busy)
    assert (card(programs, "lapse")["state"], card(programs, "lapse")["pulses"]) == ("Found", 0)
    work.checks.clear()
    programs.check_all()
    # As many lines pulse as the card had, so nothing under it moves.
    assert [(row["state"], row["pulses"]) for row in programs.rows if row["id"] in ("alass", "lapse")] == [
        ("Checking…", 0),
        ("Checking…", 2),
    ]
    work.checks.set()
    qtbot.waitUntil(lambda: not programs.busy)
    programs._pending["lapse"] = "waits"
    work.checks.clear()
    programs.keep("lapse")  # one check: on its own card alone
    lapse = card(programs, "lapse")
    assert (lapse["state"], lapse["pulses"], lapse["pending"]) == ("Checking…", 2, False)
    assert card(programs, "alass")["state"] == "Not found"
    work.checks.set()
    qtbot.waitUntil(lambda: not programs.busy)
    assert card(programs, "lapse")["state"] == "Found"
    assert set(said) == {CLOSED}


def test_closing_settings_clears_what_was_read_and_cancels_a_download(
    qapp: QApplication, qtbot: QtBot, work: Work
) -> None:
    programs = shown(qtbot)
    downloading(programs, qtbot)
    programs.stop()
    assert programs.message == CLOSED
    qtbot.waitUntil(lambda: not programs.busy)
    programs.show()
    assert (programs.message, programs.question) == (CLOSED, {})
    work.downloads.set()
    programs.download("lapse")
    qtbot.waitUntil(lambda: bool(programs.question))
    programs.answer(True)
    qtbot.waitUntil(lambda: programs.dismissable)
    programs.stop()
    programs.show()
    assert programs.message == CLOSED


def test_closing_settings_while_a_release_is_looked_up_is_a_no(qapp: QApplication, qtbot: QtBot, work: Work) -> None:
    programs = shown(qtbot)
    programs.download("lapse")
    programs.stop()
    qtbot.waitUntil(lambda: not programs.busy)
    programs.show()
    assert (programs.message, programs.question) == (CLOSED, {})


@pytest.mark.parametrize("fails", [False, True])
def test_a_removal_goes_on_after_settings_closed(qapp: QApplication, qtbot: QtBot, work: Work, fails: bool) -> None:
    own_lapse(work)
    programs = shown(qtbot)
    removing(programs, qtbot)
    under_way = ("Moving LAPSE to the Recycle Bin…", "muted", False, False)
    assert bar(programs) == under_way
    programs.stop()
    programs.show()
    assert bar(programs) == under_way  # there again while it lasts
    programs.stop()
    work.error = OSError("access denied") if fails else None
    work.bin.set()
    qtbot.waitUntil(lambda: not programs.busy)
    programs.show()
    # The card says what went well; a failure nobody has read is still there.
    assert programs.message == ("LAPSE: access denied" if fails else CLOSED)


def _all(item: QQuickItem) -> Iterator[QQuickItem]:
    yield item
    for child in item.childItems():
        yield from _all(child)


def test_the_bar_slides_open_stays_in_place_and_answers_the_keyboard(
    load: Any, controller: WindowController, qtbot: QtBot, work: Work, qt_warnings: Any
) -> None:
    window = load.window
    dialog = window.findChild(QObject, "settings")
    load.run('app.settings.open("programs")')
    qtbot.waitUntil(lambda: dialog.property("opened"))
    programs = controller.settings.programs
    qtbot.waitUntil(lambda: not programs.busy)
    load()

    def item(name: str) -> QQuickItem:
        return next(i for i in _all(window.contentItem()) if i.objectName() == name)

    def top(name: str) -> float:
        return item(name).mapToScene(QPointF(0, 0)).y()

    text, button = item("programsMessage"), item("programsBarButton")
    flick = item("remove_lapse").parentItem()  # the list the cards scroll in
    while flick.property("contentY") is None:
        flick = flick.parentItem()
    assert not text.isVisible()
    closed_at = flick.mapToScene(QPointF(0, 0)).y()
    title_at = top("recheck")

    downloading(programs, qtbot)
    qtbot.waitUntil(lambda: flick.mapToScene(QPointF(0, 0)).y() > closed_at + button.height())
    assert text.property("text") == "Downloading LAPSE: 14.2 MB of 24.6 MB"
    assert button.property("text") == "Cancel"
    qtbot.wait(300)  # the slide has ended
    bar_at = top("programsMessage")
    flick.setProperty("contentY", 400)
    load()
    assert (top("recheck"), top("programsMessage")) == (title_at, bar_at)

    button.forceActiveFocus()
    work.downloads.set()
    qtbot.waitUntil(lambda: programs.dismissable)
    load()
    assert (text.property("text"), button.property("text")) == ("LAPSE 2.1.0 is installed.", "Done")
    assert button.hasActiveFocus()  # Cancel became Done under the keyboard
    QTest.keyClick(window, Qt.Key.Key_Space)
    assert programs.message == CLOSED
    assert text.property("text") == "LAPSE 2.1.0 is installed."  # still said while the bar slides shut
    qtbot.waitUntil(lambda: not text.isVisible())
    qtbot.waitUntil(lambda: flick.mapToScene(QPointF(0, 0)).y() == closed_at)  # laid out with the next frame
    QTest.keyClick(window, Qt.Key.Key_Escape)  # the keyboard still reaches the dialog
    qtbot.waitUntil(lambda: not dialog.property("visible"))
    assert load() == []
    assert qt_warnings() == []
