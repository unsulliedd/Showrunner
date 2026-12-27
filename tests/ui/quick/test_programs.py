"""Settings → Programs: checks on a pool thread, a download only after a yes, an installer only after a second yes,
Cancel, and "Get it" opening the section on its program."""

from __future__ import annotations

import threading
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, QThreadPool
from PySide6.QtWidgets import QApplication
from pytestqt.qtbot import QtBot

from showrunner.app.dependencies import service
from showrunner.tools.dependencies.detect import DependencyStatus, Location, State
from showrunner.tools.dependencies.install import Asset, DownloadPlan, InstallCancelledError
from showrunner.tools.dependencies.specs import SPEC_BY_ID, SPECS, Archive
from showrunner.ui.quick import programs as programs_module
from showrunner.ui.quick.programs import GROUPS, Programs, group, row
from showrunner.ui.quick.window import WindowController


@pytest.fixture
def statuses(monkeypatch: pytest.MonkeyPatch) -> dict[str, DependencyStatus]:
    found = {spec.id: DependencyStatus(spec.id, State.MISSING) for spec in SPECS}
    monkeypatch.setattr(service, "check_all", lambda cancel=None: dict(found))
    monkeypatch.setattr(service, "check", lambda spec, cancel=None: found[spec.id])
    return found


def test_a_row_says_the_state_the_version_and_what_it_turns_on() -> None:
    spec = SPEC_BY_ID["mkvtoolnix"]
    found = row(spec, DependencyStatus(spec.id, State.FOUND, Path("tools") / "mkvmerge", version="88.0"), False)
    assert found["state"] == "Found"
    assert found["tone"] == "add"
    assert found["details"] == ["Version 88.0", str(Path("tools") / "mkvmerge")]
    # Whether a newer version exists is not known here: a working program is not told to update.
    assert (found["download"], found["download_kind"]) == ("Download again", "outline")
    old = row(spec, DependencyStatus(spec.id, State.OUTDATED, Path("tools") / "mkvmerge", version="40.0"), False)
    assert (old["download"], old["download_kind"]) == ("Update", "primary")
    assert found["unlocks"].startswith("Turns on: ")
    checking = row(spec, None, False)
    assert checking["state"] == "Checking…"
    assert (checking["download"], checking["download_kind"]) == ("Download", "primary")


def test_the_first_show_checks_every_program_once(
    qapp: QApplication, qtbot: QtBot, statuses: dict[str, DependencyStatus]
) -> None:
    programs = Programs()
    with qtbot.waitSignal(programs.statuses_changed):
        programs.show("ffmpeg")
    qtbot.waitUntil(lambda: not programs.busy)
    assert programs.focus == "ffmpeg"
    assert [r["id"] for r in programs.rows] == [spec.id for spec in SPECS]
    programs.show()
    assert not programs.busy


def test_every_program_sits_in_exactly_one_group_in_the_order_of_the_page() -> None:
    ids = [spec_id for _key, members in GROUPS for spec_id in members]
    assert sorted(ids) == sorted(spec.id for spec in SPECS)
    assert len(ids) == len(set(ids))
    assert dict(GROUPS) == {
        "video": ("mkvtoolnix", "ffmpeg", "libmpv"),
        "ocr": ("tesseract",),
        "sync": ("alass", "lapse"),
        "speech": ("silero", "meaning", "speech", "turkish"),
        "ai": ("ollama", "llama_cpp"),
    }


def test_a_group_counts_its_found_programs_once_every_one_was_checked() -> None:
    rows = [{"id": "alass"}, {"id": "lapse"}]
    found = DependencyStatus("alass", State.FOUND)
    assert group("sync", rows, [found, None])["found"] == ""
    shown = group("sync", rows, [found, DependencyStatus("lapse", State.MISSING)])
    assert (shown["name"], shown["found"], shown["rows"]) == ("Sync", "1 of 2 found", rows)
    # A server that is installed but not running counts as found: the program is there.
    servers = [DependencyStatus("ollama", State.STOPPED), DependencyStatus("llama_cpp", State.BROKEN)]
    assert group("ai", rows, servers)["found"] == "1 of 2 found"


def test_the_groups_carry_the_rows_by_their_programs(
    qapp: QApplication, qtbot: QtBot, statuses: dict[str, DependencyStatus]
) -> None:
    programs = Programs()
    with qtbot.waitSignal(programs.statuses_changed):
        programs.show()
    qtbot.waitUntil(lambda: not programs.busy)
    shown = programs.groups
    assert [g["name"] for g in shown] == [
        "Video and muxing",
        "Reading picture subtitles",
        "Sync",
        "Speech and meaning",
        "AI servers",
    ]
    assert [[r["id"] for r in g["rows"]] for g in shown] == [list(members) for _key, members in GROUPS]
    assert shown[0]["found"] == "0 of 3 found"


def test_the_silero_row_is_a_bundle_with_no_locate_and_says_why_it_does_not_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spec = SPEC_BY_ID["silero"]
    monkeypatch.setattr(programs_module, "system_tag", lambda: "cp314-win_amd64")
    model = Path("tools") / "silero" / "silero_vad.onnx"
    missing = row(spec, DependencyStatus(spec.id, State.MISSING), False)
    assert (missing["name"], missing["state"], missing["details"], missing["problem"]) == (
        "Silero voice detection",
        "Not found",
        [],
        "",
    )
    assert (missing["locatable"], missing["downloadable"], missing["download"]) == (False, True, "Download")
    assert missing["unlocks"] == (
        "Turns on: telling voices from music and effects, for the speech check and holes on every audio track"
    )
    found = row(spec, DependencyStatus(spec.id, State.FOUND, model, Location.TOOLS, "6.2"), False)
    assert found["details"] == [
        "Silero 6.2 with onnxruntime 1.32.0 · Installed by Showrunner",
        str(model.parent),
    ]
    assert not found["downloadable"]  # loaded, and pinned: only the official page
    assert row(SPEC_BY_ID["ffmpeg"], DependencyStatus("ffmpeg", State.FOUND, Path("ffmpeg")), False)["downloadable"]
    other = DependencyStatus(spec.id, State.BROKEN, model, Location.TOOLS, "6.2", "other-system: cp312-win_amd64")
    broken = row(spec, other, False)
    assert (broken["state"], broken["details"]) == ("Does not run", [])
    assert broken["problem"] == "Made for Python 3.12; Showrunner now runs on 3.14"
    assert (broken["download"], broken["download_kind"]) == ("Download", "primary")
    failed = row(spec, replace(other, detail="onnxruntime does not load: DLL load failed\nmore"), False)
    assert failed["problem"] == "onnxruntime does not load: DLL load failed"
    monkeypatch.setattr(programs_module, "system_tag", lambda: "cp314-win_arm64")
    elsewhere = row(spec, DependencyStatus(spec.id, State.MISSING), False)
    assert (elsewhere["state"], elsewhere["details"]) == (
        "Not found",
        ["No download for this system (cp314-win_arm64)"],
    )
    assert not elsewhere["downloadable"]
    # Every program that is not a bundle can be located and downloaded as before.
    assert row(SPEC_BY_ID["ffmpeg"], None, False)["locatable"]


def test_a_bundle_asks_once_naming_every_host_it_downloads_from(
    qapp: QApplication, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    assets = (
        Asset("https://files.pythonhosted.org/packages/w.whl", "w.whl", 17_123_630, "a" * 64),
        Asset("https://raw.githubusercontent.com/m/silero_vad.onnx", "silero_vad.onnx", 2_327_524, "b" * 64),
    )
    plan = DownloadPlan("silero", SPEC_BY_ID["silero"].source.variants[0], "6.2", assets)
    monkeypatch.setattr(service, "plan_download", lambda spec_id, variant=None: plan)
    programs = Programs()
    programs.download("silero", "")
    qtbot.waitUntil(lambda: bool(programs.question))
    assert programs.question["text"] == (
        "Download Silero voice detection 6.2 (19.5 MB) from files.pythonhosted.org and raw.githubusercontent.com "
        "and install it into Showrunner's tools folder?"
    )
    programs.answer(False)


def test_a_download_waits_for_a_yes(
    qapp: QApplication, qtbot: QtBot, statuses: dict[str, DependencyStatus], monkeypatch: pytest.MonkeyPatch
) -> None:
    installed: list[str] = []
    monkeypatch.setattr(service, "plan_download", lambda spec_id, variant=None: _plan(spec_id, Archive.ZIP))

    def install(plan: Any, progress: Any, cancel: threading.Event) -> DependencyStatus:
        progress(1_000_000, 2_000_000)
        installed.append(plan.spec_id)
        return DependencyStatus(plan.spec_id, State.FOUND, Path("tools") / "ffmpeg", version="7.1")

    monkeypatch.setattr(service, "install", install)
    programs = Programs()
    programs.download("ffmpeg", "")
    qtbot.waitUntil(lambda: bool(programs.question))
    assert "example.org" in programs.question["text"]
    programs.answer(False)
    assert installed == []
    assert not programs.question
    programs.download("ffmpeg", "")
    qtbot.waitUntil(lambda: bool(programs.question))
    with qtbot.waitSignal(programs.statuses_changed):
        programs.answer(True)
    qtbot.waitUntil(lambda: not programs.busy)
    assert installed == ["ffmpeg"]
    assert programs.tone == "add"
    assert "7.1" in programs.message


def test_an_installer_starts_only_after_a_second_yes(
    qapp: QApplication, qtbot: QtBot, statuses: dict[str, DependencyStatus], monkeypatch: pytest.MonkeyPatch
) -> None:
    started: list[Path] = []
    monkeypatch.setattr(service, "plan_download", lambda spec_id, variant=None: _plan(spec_id, Archive.INSTALLER))
    monkeypatch.setattr(service, "download_installer", lambda plan, progress, cancel: Path("setup.exe"))
    monkeypatch.setattr(service, "start_installer", started.append)
    programs = Programs()
    programs.download("tesseract", "")
    qtbot.waitUntil(lambda: bool(programs.question))
    programs.answer(True)
    qtbot.waitUntil(lambda: bool(programs.question) and "installer" in programs.question["title"].lower())
    assert started == []
    programs.answer(False)
    assert started == []
    assert "setup.exe" in programs.message
    programs.download("tesseract", "")
    qtbot.waitUntil(lambda: bool(programs.question))
    programs.answer(True)
    qtbot.waitUntil(lambda: bool(programs.question) and "installer" in programs.question["title"].lower())
    programs.answer(True)
    assert started == [Path("setup.exe")]


def test_cancel_stops_a_download_and_nothing_changes(
    qapp: QApplication, qtbot: QtBot, statuses: dict[str, DependencyStatus], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(service, "plan_download", lambda spec_id, variant=None: _plan(spec_id, Archive.ZIP))

    def install(plan: Any, progress: Any, cancel: threading.Event) -> DependencyStatus:
        assert cancel.wait(5)
        raise InstallCancelledError()

    monkeypatch.setattr(service, "install", install)
    programs = Programs()
    programs.download("ffmpeg", "")
    qtbot.waitUntil(lambda: bool(programs.question))
    programs.answer(True)
    assert (programs.message != "", programs.cancellable, programs.dismissable) == (True, True, False)
    programs.cancel()
    assert (programs.message, programs.cancellable) == ("", False)  # at once, while the job still ends
    programs._report_progress(1, 2)  # a block that was on its way when Cancel came
    assert programs.message == ""
    qtbot.waitUntil(lambda: not programs.busy)
    assert programs.message == ""


def test_get_it_opens_settings_on_the_program(
    qapp: QApplication, qtbot: QtBot, statuses: dict[str, DependencyStatus]
) -> None:
    controller = WindowController(statuses=lambda: {})
    with qtbot.waitSignal(controller.settings.open_asked) as opened:
        controller.get_program("mkvtoolnix")
    assert opened.args == ["programs"]
    assert controller.settings.programs.focus == "mkvtoolnix"
    qtbot.waitUntil(lambda: not controller.settings.programs.busy)
    controller.deleteLater()


def _plan(spec_id: str, archive: Archive) -> DownloadPlan:
    variant = replace(SPEC_BY_ID[spec_id].source.variants[0], archive=archive)
    return DownloadPlan(spec_id, variant, "1.0", (Asset("https://example.org/tool", "tool", 2_000_000, None),))


def test_closing_during_the_first_check_keeps_it_and_a_question_is_a_no(
    qapp: QApplication, qtbot: QtBot, statuses: dict[str, DependencyStatus], monkeypatch: pytest.MonkeyPatch
) -> None:
    programs = Programs()
    programs.show()
    programs.stop()  # Settings closed while the check runs: the check goes on
    qtbot.waitUntil(lambda: not programs.busy)
    assert programs.statuses == statuses
    programs.show()
    monkeypatch.setattr(service, "plan_download", lambda spec_id, variant=None: _plan(spec_id, Archive.ZIP))
    programs.download("ffmpeg", "")
    qtbot.waitUntil(lambda: bool(programs.question))
    programs.stop()
    assert not programs.question


def test_a_check_that_ends_after_its_window_is_gone_reaches_nothing(qapp: QApplication, qtbot: QtBot) -> None:
    release = threading.Event()
    checked = threading.Event()

    def slow_check() -> dict[str, DependencyStatus]:
        checked.set()
        release.wait(10)
        return {}

    controller = WindowController(statuses=slow_check)
    controller.start()
    assert checked.wait(10)
    controller.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    release.set()
    assert QThreadPool.globalInstance().waitForDone(10_000)
    # The result would call into the deleted window; pytest-qt fails the test on an exception in a slot.
    qtbot.wait(50)


def test_the_meaning_row_names_its_libraries_and_asks_with_no_version(
    qapp: QApplication, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec = SPEC_BY_ID["meaning"]
    monkeypatch.setattr(programs_module, "system_tag", lambda: "cp314-win_amd64")
    model = Path("tools") / "meaning" / "model_quantized.onnx"
    missing = row(spec, DependencyStatus(spec.id, State.MISSING), False)
    assert (missing["name"], missing["downloadable"], missing["locatable"]) == ("Line pairing by meaning", True, False)
    assert missing["unlocks"] == (
        "Turns on: matching each subtitle line to the reference line that says the same thing, so the sync can "
        "correct the frame rate and find cuts"
    )
    found = row(spec, DependencyStatus(spec.id, State.FOUND, model, Location.TOOLS, ""), False)
    assert found["details"] == [
        "multilingual-e5-small with onnxruntime 1.32.0 and tokenizers 0.23.3 · Installed by Showrunner",
        str(model.parent),
    ]
    assert not found["downloadable"]
    assets = tuple(
        Asset(f"https://{host}/{name}", name, size, "a" * 64)
        for host, name, size in (
            ("files.pythonhosted.org", "o.whl", 17_123_630),
            ("files.pythonhosted.org", "t.whl", 2_872_101),
            ("huggingface.co", "model_quantized.onnx", 118_308_185),
            ("huggingface.co", "tokenizer.json", 17_082_730),
        )
    )
    plan = DownloadPlan("meaning", spec.source.variants[0], "", assets)
    monkeypatch.setattr(service, "plan_download", lambda spec_id, variant=None: plan)
    programs = Programs()
    programs.download("meaning", "")
    qtbot.waitUntil(lambda: bool(programs.question))
    assert programs.question["text"] == (
        "Download Line pairing by meaning (155.4 MB) from files.pythonhosted.org and huggingface.co "
        "and install it into Showrunner's tools folder?"
    )
    programs.answer(False)


def test_the_speech_row_names_whisper_and_its_libraries(
    qapp: QApplication, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec = SPEC_BY_ID["speech"]
    monkeypatch.setattr(programs_module, "system_tag", lambda: "cp314-win_amd64")
    model = Path("tools") / "speech" / "model.bin"
    missing = row(spec, DependencyStatus(spec.id, State.MISSING), False)
    assert (missing["name"], missing["downloadable"], missing["locatable"]) == ("Speech to text", True, False)
    assert missing["unlocks"] == (
        "Turns on: hearing the reference's words with their times, so re-split starts lines where their words are "
        "said, and lines in a foreign-language stretch land on what is said there"
    )
    found = row(spec, DependencyStatus(spec.id, State.FOUND, model, Location.TOOLS, ""), False)
    assert found["details"] == [
        "Whisper small with CTranslate2 4.9.3 and tokenizers 0.23.3 · Installed by Showrunner",
        str(model.parent),
    ]
    assert not found["downloadable"]
    # Every system it is pinned for has its wheel of CTranslate2, tokenizers and the model's four files.
    assert all(len(files) == 6 for _, files in spec.source.files)


def test_the_turkish_row_names_its_library(monkeypatch: pytest.MonkeyPatch) -> None:
    spec = SPEC_BY_ID["turkish"]
    monkeypatch.setattr(programs_module, "system_tag", lambda: "cp314-win_amd64")
    missing = row(spec, DependencyStatus(spec.id, State.MISSING), False)
    assert (missing["name"], missing["downloadable"], missing["locatable"]) == ("Turkish word analysis", True, False)
    assert missing["unlocks"] == (
        "Turns on: telling the phrases of Turkish lines by grammar rather than by word lists, so re-split by timing "
        "cuts them better"
    )
    record = Path("tools") / "turkish" / "bundle.json"
    found = row(spec, DependencyStatus(spec.id, State.FOUND, record, Location.TOOLS, ""), False)
    assert found["details"] == ["zeyrek 1.1.0 · Installed by Showrunner", str(record.parent)]
