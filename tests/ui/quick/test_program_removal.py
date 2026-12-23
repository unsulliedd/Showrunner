"""Remove… on Settings → Programs: shown where the app's own folder is there, refused while a job or the app's llama.cpp
server runs, asked once with the size, then to a stand-in Recycle Bin; a folder in use waits for the next start with
Keep it; a bin that refuses asks "Delete for good?"; a copy found elsewhere says where it came from."""

from __future__ import annotations

import os
import shutil
import threading
from collections.abc import Sequence
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication
from pytestqt.qtbot import QtBot

from showrunner.app.ai import ServerState, ServerStatus
from showrunner.app.dependencies import service
from showrunner.app.storage.paths import tools_dir
from showrunner.tools.dependencies.detect import DependencyStatus, Location, State, file_name
from showrunner.tools.dependencies.remove import REMOVE_LIST, Refused
from showrunner.tools.dependencies.specs import SPEC_BY_ID, SPECS
from showrunner.tools.recycle import RecycleRefusedError
from showrunner.ui.quick.programs import Programs, _features, removal_fields, row
from showrunner.ui.quick.window import WindowController

from .test_server_view import FakeServer


@pytest.fixture
def statuses(monkeypatch: pytest.MonkeyPatch) -> dict[str, DependencyStatus]:
    found = {spec.id: DependencyStatus(spec.id, State.MISSING) for spec in SPECS}
    monkeypatch.setattr(service, "check_all", lambda cancel=None: dict(found))
    monkeypatch.setattr(service, "check", lambda spec, cancel=None: found[spec.id])
    return found


@pytest.fixture
def recycled(monkeypatch: pytest.MonkeyPatch, data_home: Path) -> list[str]:
    taken: list[str] = []

    def recycle(paths: Sequence[Path]) -> None:
        (data_home / "recycled").mkdir(exist_ok=True)
        for path in paths:
            os.rename(path, data_home / "recycled" / path.name)
            taken.append(path.name)

    monkeypatch.setattr(service, "recycle", recycle)
    return taken


def own(spec_id: str, statuses: dict[str, DependencyStatus]) -> Path:
    """The app's own copy of the program in the tools folder, found there."""
    folder = tools_dir() / spec_id
    folder.mkdir(parents=True)
    path = folder / file_name(SPEC_BY_ID[spec_id].executables[0])
    path.write_bytes(b"x" * 2_500_000)
    statuses[spec_id] = DependencyStatus(spec_id, State.FOUND, path, Location.TOOLS, "1.0")
    return folder


def shown(qtbot: QtBot) -> Programs:
    programs = Programs()
    programs.show()
    qtbot.waitUntil(lambda: not programs.busy)
    return programs


def card(programs: Programs, spec_id: str) -> dict[str, object]:
    return next(r for r in programs.rows if r["id"] == spec_id)


def asked(programs: Programs, qtbot: QtBot, spec_id: str) -> dict[str, object]:
    programs.remove(spec_id)
    qtbot.waitUntil(lambda: bool(programs.question))
    return programs.question


def test_only_a_card_with_the_apps_own_folder_offers_remove() -> None:
    path = Path("ffmpeg.exe")
    for location, where, apps in (
        (Location.USER, "Showrunner uses this copy and never removes it.", False),
        (Location.PATH, "Installed outside Showrunner: remove it where it was installed.", False),
        (
            Location.INSTALL_DIR,
            "Showrunner did not install it, so it does not remove it: use Installed apps in Windows Settings.",
            True,
        ),
    ):
        status = DependencyStatus("ffmpeg", State.FOUND, path, location, "7.1")
        fields = removal_fields(status, False, "")
        assert (fields["removable"], fields["where"], fields["installed_apps"]) == (False, where, apps)
    tools = DependencyStatus("ffmpeg", State.FOUND, path, Location.TOOLS, "8.0")
    assert removal_fields(tools, True, "")["removable"]
    assert removal_fields(tools, True, "")["where"] == ""
    # A chosen copy wins, but the app's own folder is still there: Remove… for that unused folder.
    chosen = DependencyStatus("ffmpeg", State.FOUND, path, Location.USER, "7.1")
    assert removal_fields(chosen, True, "")["removable"]
    install_dir = row(
        SPEC_BY_ID["mkvtoolnix"], DependencyStatus("mkvtoolnix", State.FOUND, path, Location.INSTALL_DIR, "95.0"), False
    )
    assert install_dir["details"][0] == "Version 95.0 · Installed with its own installer"


def test_remove_asks_once_with_the_size_then_the_folder_goes_to_the_bin(
    qapp: QApplication, qtbot: QtBot, statuses: dict[str, DependencyStatus], recycled: list[str]
) -> None:
    own("lapse", statuses)
    programs = shown(qtbot)
    assert card(programs, "lapse")["remove_enabled"]
    question = asked(programs, qtbot, "lapse")
    assert (question["title"], question["yes_text"], question["danger"]) == ("Remove LAPSE?", "Remove", True)
    assert question["text"] == (
        "Its folder in Showrunner's tools folder (2.5 MB) goes to the Recycle Bin. "
        f"Off until it is downloaded again: {_features(SPEC_BY_ID['lapse'])}."
    )
    assert recycled == []  # nothing before the yes
    statuses["lapse"] = DependencyStatus("lapse", State.MISSING)
    with qtbot.waitSignal(programs.statuses_changed):  # the status bar, the plans and Preview follow
        programs.answer(True)
        assert (card(programs, "lapse")["remove"], card(programs, "alass")["remove"]) == ("Removing…", "Remove…")
        qtbot.waitUntil(lambda: not programs.busy)
    assert recycled == ["lapse"]
    assert (programs.message, programs.tone) == ("LAPSE went to the Recycle Bin.", "add")
    lapse = card(programs, "lapse")
    assert (lapse["state"], lapse["removable"], lapse["downloadable"]) == ("Not found", False, True)


def test_a_copy_found_elsewhere_is_named_in_the_question(
    qapp: QApplication, qtbot: QtBot, statuses: dict[str, DependencyStatus], monkeypatch: pytest.MonkeyPatch
) -> None:
    own("lapse", statuses)
    monkeypatch.setattr(service, "removal_facts", lambda spec_id: service.RemovalFacts(2_500_000, Location.PATH))
    programs = shown(qtbot)
    assert asked(programs, qtbot, "lapse")["text"].endswith("Showrunner then uses the copy found on PATH.")
    programs.answer(False)


def test_a_running_job_holds_every_remove_back_even_one_asked_before_it_started(
    qapp: QApplication, qtbot: QtBot, statuses: dict[str, DependencyStatus], recycled: list[str]
) -> None:
    own("lapse", statuses)
    programs = shown(qtbot)
    asked(programs, qtbot, "lapse")
    running = [True]
    programs.job_running = lambda: running[0]
    lapse = card(programs, "lapse")
    assert (lapse["remove_enabled"], lapse["remove_wait"], lapse["remove_refusal"]) == (
        False,
        "Waits for the running job.",
        "",
    )
    programs.answer(True)  # the job started while the question was open
    assert (programs.message, programs.tone) == ("Waits for the running job.", "drop")
    assert recycled == []
    assert (tools_dir() / "lapse").is_dir()
    programs.remove("lapse")
    assert not programs.busy
    assert not programs.question


def test_the_apps_llama_server_holds_its_remove_back(
    qapp: QApplication, qtbot: QtBot, statuses: dict[str, DependencyStatus]
) -> None:
    own("llama_cpp", statuses)
    own("lapse", statuses)
    programs = shown(qtbot)
    programs.server_running = lambda: True
    llama = card(programs, "llama_cpp")
    assert (llama["remove_enabled"], llama["remove_refusal"]) == (False, "Stop its server on the AI models page first.")
    assert card(programs, "lapse")["remove_enabled"]  # only llama.cpp is held back by its server
    programs.remove("llama_cpp")
    assert not programs.busy


def test_a_folder_in_use_is_removed_at_the_next_start_unless_kept(
    qapp: QApplication, qtbot: QtBot, statuses: dict[str, DependencyStatus], monkeypatch: pytest.MonkeyPatch
) -> None:
    own("speech", statuses)
    statuses["speech"] = DependencyStatus("speech", State.FOUND, tools_dir() / "speech" / "model.bin", Location.TOOLS)
    monkeypatch.setattr(service.removing, "hold", lambda tools, spec_id: None)  # its libraries are open
    programs = shown(qtbot)
    asked(programs, qtbot, "speech")
    programs.answer(True)
    speech = card(programs, "speech")
    assert (speech["state"], speech["tone"], speech["pending"], speech["removable"]) == (
        "Removed at the next start",
        "change",
        True,
        False,
    )
    assert speech["where"] == (
        "Its files are open, by Showrunner itself or another program; its folder goes to the Recycle Bin when "
        "Showrunner next starts, before anything uses it."
    )
    assert (tools_dir() / REMOVE_LIST).read_text(encoding="utf-8") == "speech\n"
    programs.keep("speech")
    qtbot.waitUntil(lambda: not programs.busy)
    assert not card(programs, "speech")["pending"]
    assert not (tools_dir() / REMOVE_LIST).exists()


def refusing(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(paths: Sequence[Path]) -> None:
        raise RecycleRefusedError("lapse is larger than the Recycle Bin of C:\\ holds")

    monkeypatch.setattr(service, "recycle", refuse)


def test_a_bin_that_refuses_asks_delete_for_good_and_a_no_puts_it_back(
    qapp: QApplication, qtbot: QtBot, statuses: dict[str, DependencyStatus], monkeypatch: pytest.MonkeyPatch
) -> None:
    own("lapse", statuses)
    refusing(monkeypatch)
    programs = shown(qtbot)
    asked(programs, qtbot, "lapse")
    programs.answer(True)
    qtbot.waitUntil(lambda: "for good" in programs.question.get("title", ""))
    question = programs.question
    assert (question["title"], question["yes_text"], question["danger"]) == ("Delete LAPSE for good?", "Delete", True)
    assert question["text"] == (
        "Its folder (2.5 MB) cannot go to the Recycle Bin: lapse is larger than the Recycle Bin of C:\\ holds. "
        "It can be downloaded again."
    )
    assert not (tools_dir() / "lapse").exists()  # held while the question waits
    programs.answer(False)
    qtbot.waitUntil(lambda: not programs.busy)
    assert (tools_dir() / "lapse").is_dir()


def test_closing_settings_on_the_delete_question_is_a_no(
    qapp: QApplication, qtbot: QtBot, statuses: dict[str, DependencyStatus], monkeypatch: pytest.MonkeyPatch
) -> None:
    own("lapse", statuses)
    refusing(monkeypatch)
    programs = shown(qtbot)
    asked(programs, qtbot, "lapse")
    programs.answer(True)
    qtbot.waitUntil(lambda: "for good" in programs.question.get("title", ""))
    programs.stop()
    qtbot.waitUntil(lambda: not programs.busy)
    assert (tools_dir() / "lapse").is_dir()


def test_delete_for_good_after_the_yes_and_a_failure_part_way_is_said_on_the_card(
    qapp: QApplication, qtbot: QtBot, statuses: dict[str, DependencyStatus], monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = own("lapse", statuses)
    refusing(monkeypatch)
    programs = shown(qtbot)

    def delete_at_yes() -> None:
        asked(programs, qtbot, "lapse")
        programs.answer(True)
        qtbot.waitUntil(lambda: "for good" in programs.question.get("title", ""))
        programs.answer(True)
        qtbot.waitUntil(lambda: not programs.busy)

    def half(path: Path) -> None:
        next(path.iterdir()).unlink()
        raise PermissionError("access denied")

    real_rmtree = shutil.rmtree
    monkeypatch.setattr(service.removing.shutil, "rmtree", half)
    delete_at_yes()
    assert folder.is_dir()  # what is left is back at its place, for a download to replace
    lapse = card(programs, "lapse")
    assert lapse["problem"] == (
        "Part of its folder could not be deleted (access denied). Download puts a fresh copy in its place."
    )
    assert lapse["downloadable"]
    (folder / file_name("lapse")).write_bytes(b"x")
    # Never monkeypatch.undo() here: it would also undo the test's data folder.
    monkeypatch.setattr(service.removing.shutil, "rmtree", real_rmtree)
    delete_at_yes()
    assert not folder.exists()
    assert programs.message == "LAPSE was deleted."


def test_one_the_bin_refused_at_the_start_is_asked_about_when_programs_opens(
    qapp: QApplication, qtbot: QtBot, statuses: dict[str, DependencyStatus]
) -> None:
    programs = Programs()
    programs.take_refused({"speech": Refused("C:\\ has no Recycle Bin", 488_000_000)})
    programs.show()
    qtbot.waitUntil(lambda: bool(programs.question))
    assert programs.question["title"] == "Delete Speech to text for good?"
    assert "488.0 MB" in programs.question["text"]
    programs.answer(False)  # stays for the next start
    programs.show()
    assert not programs.question


def test_the_start_removes_what_waits_before_the_first_check(
    controller: WindowController,
    qtbot: QtBot,
    statuses: dict[str, DependencyStatus],
    recycled: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    own("lapse", statuses)
    (tools_dir() / REMOVE_LIST).write_text("lapse\n", encoding="utf-8")
    order: list[str] = []
    asking = threading.Event()
    bin_takes = service.recycle

    def late(paths: Sequence[Path]) -> None:
        assert asking.wait(10)  # the first check is already asked for while the folder is still to go
        bin_takes(paths)

    def check() -> dict[str, DependencyStatus]:
        asking.set()
        service.program_file("lapse")
        order.append(f"check, lapse there: {(tools_dir() / 'lapse').exists()}")
        return {}

    monkeypatch.setattr(service, "recycle", late)
    controller.found._check = check  # type: ignore[method-assign]
    controller.start()
    qtbot.waitUntil(lambda: bool(order))
    assert order == ["check, lapse there: False"]
    assert recycled == ["lapse"]


def test_the_cards_follow_the_windows_jobs_and_its_llama_server(
    controller: WindowController, statuses: dict[str, DependencyStatus], monkeypatch: pytest.MonkeyPatch
) -> None:
    programs = controller.settings.programs_view
    assert not programs.job_running()
    monkeypatch.setattr(type(controller.jobs), "busy", property(lambda self: True))
    assert programs.job_running()
    server = FakeServer()
    controller.settings.server_view.server = server  # type: ignore[assignment]
    assert not programs.server_running()
    server.now = ServerStatus(ServerState.RUNNING, 9931, "model.gguf")
    assert programs.server_running()
    seen: list[int] = []
    programs.changed.connect(lambda: seen.append(1))
    controller.settings.server_view.changed.emit()
    assert seen  # the server started: the cards are drawn again
