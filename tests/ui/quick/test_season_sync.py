"""Review's Sync view on a season: what it lists, a shift from it, its undo, the place's actions, the way from stretch
to stretch, and the bar above the lines."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from pytestqt.qtbot import QtBot

from showrunner.app.jobs.results import ResultStore
from showrunner.app.jobs.run import JobResult
from showrunner.app.library.library import Library
from showrunner.app.storage.paths import results_dir
from showrunner.core.cue import Cue
from showrunner.stages.subtitles import Lines
from showrunner.stages.subtitles.edits import Anchor, MovedEdit, lay
from showrunner.ui.quick.preview import subtitle_work
from showrunner.ui.quick.review import line_rows
from showrunner.ui.quick.window import WindowController

from .conftest import program_statuses, with_engines
from .season_syncs import make_syncs, real_files
from .test_choices import open_season, settle
from .test_name_rows import _click, _visible
from .test_sync_review import subtitle_job


@pytest.fixture
def controller(qapp: QApplication) -> Iterator[WindowController]:
    controller = WindowController(statuses=program_statuses, make_pipeline=with_engines)
    yield controller
    controller.deleteLater()


@pytest.fixture
def season(controller: WindowController, library: Library, qtbot: QtBot, tmp_path: Path) -> list[Path]:
    open_season(controller, real_files(library, tmp_path), qtbot)
    controller.set_subtitle_choice("output", "new-file")
    controller.set_subtitle_choice("sync", "ffsubsync")
    settle(controller, qtbot)
    paths = make_syncs(controller, ResultStore(results_dir()))
    controller.results_gone()
    read(controller, qtbot)
    return paths


def read(controller: WindowController, qtbot: QtBot) -> None:
    """Until every plan and every reading of the syncs is in, the ones that follow them too."""
    syncs = controller.review_screen.syncs
    for _ in range(3):
        qtbot.waitUntil(lambda: not controller.planning and not syncs._reader.busy)
        QApplication.processEvents()


def cards(controller: WindowController) -> dict[str, dict[str, Any]]:
    return {card["title"]: card for card in controller.review_screen.syncs.view["cards"]}


def counts(controller: WindowController) -> dict[str, str]:
    return {row["label"]: row["count"] for row in controller.review_screen.view["places"]}


def test_the_season_lists_what_needs_review_and_a_shift_clears_it_everywhere(
    controller: WindowController, season: list[Path], qtbot: QtBot
) -> None:
    review, syncs = controller.review_screen, controller.review_screen.syncs
    assert syncs.mode == "lines"
    assert syncs.view["switch"][1]["count"] == "4"
    syncs.pick("sync")
    shown = cards(controller)
    assert list(shown) == ["01  Episode One", "03  Episode Three", "05  Episode Five", "06  Episode Six"]
    assert syncs.view["need"] == "4 of 10 episodes need review"
    first = shown["01  Episode One"]
    assert [(r["time"], r["off"], r["why"], r["action"], r["can"]) for r in first["rows"]] == [
        ("12:00\N{EN DASH}14:00", "1.2 s early", "off the speech", "Shift +1.2 s", True),
        ("26:00\N{EN DASH}28:00", "1.5 s early", "off the speech", "Shift +1.5 s", True),
    ]
    third = shown["03  Episode Three"]["rows"]
    assert third[0]["why"] == "off the speech, a whole part"
    assert (third[1]["off"], third[1]["action"], third[1]["can"]) == ("4 s off or more", "Shift", False)
    sixth = shown["06  Episode Six"]
    assert (sixth["show"], [r["kind"] for r in sixth["rows"]]) == (True, ["whole"])
    assert "score 0.18" in sixth["rows"][0]["why"]
    assert counts(controller)["06  Episode Six"] == "no stretch"
    assert counts(controller)["02  Episode Two"] == ""

    # The strip of a chosen stretch: the voice, the lines now and the lines shifted onto it.
    syncs.select(first["key"], first["rows"][0]["id"])
    voice, now, shifted = syncs.view["strip"]["rows"]
    assert (voice["tone"], now["tone"], shifted["tone"]) == ("voice", "now", "shifted")
    assert len(voice["blocks"]) == len(shifted["blocks"])
    assert shifted["blocks"][1] == pytest.approx(voice["blocks"][1], abs=0.01)
    assert (syncs.view["strip"]["start"], syncs.view["strip"]["end"]) == ("12:00", "12:40")

    syncs.act(first["key"], first["rows"][0]["id"])
    read(controller, qtbot)
    assert controller.model.dot(season[0]) == "needs_look"
    syncs.act(
        first["key"], next(r["id"] for r in cards(controller)["01  Episode One"]["rows"] if r["kind"] == "stretch")
    )
    read(controller, qtbot)
    first = cards(controller)["01  Episode One"]
    assert (first["fine"], first["accept"]) == ("no longer needs review", False)
    assert [r["why"] for r in first["rows"]] == ["was off the speech · now 0.0 s off"] * 2
    assert counts(controller)["01  Episode One"] == "shifted"
    assert controller.model.dot(season[0]) != "needs_look"
    assert "2 stretches shifted" in next(
        line["text"]
        for row in controller.preview["rows"]
        if row.get("path") == str(season[0])
        for line in row["detail"]
        if line["label"] == "Sync"
    )

    # Undo on one of them brings the file back, and Ctrl+Z on the file's lines takes the undo back.
    syncs.act(first["key"], "shift:0")
    read(controller, qtbot)
    assert controller.model.dot(season[0]) == "needs_look"
    review.show_file(str(season[0]), 0)
    review.undo()
    read(controller, qtbot)
    assert cards(controller)["01  Episode One"]["fine"] != ""


def test_every_stretch_and_every_accept_reach_the_place(
    controller: WindowController, season: list[Path], qtbot: QtBot
) -> None:
    syncs = controller.review_screen.syncs
    syncs.pick("sync")
    assert [entry["text"] for entry in syncs.view["shift_menu"]] == ["In this episode (2)", "In Season 1 (4)"]
    syncs.shift_every(True)
    read(controller, qtbot)
    assert syncs.view["note"] == "Shifted 4 stretches in 3 episodes. 1 is too far off to measure."
    assert syncs.view["need"] == "2 of 10 episodes need review"
    assert not syncs.view["can_shift"]
    assert [entry["text"] for entry in syncs.view["accept_menu"]] == ["This episode", "Every episode in Season 1 (2)"]
    syncs.accept_every(True)
    read(controller, qtbot)
    assert syncs.view["need"] == ""
    assert "count" not in syncs.view["switch"][1] or syncs.view["switch"][1]["count"] == ""
    assert all(controller.model.dot(path) != "needs_look" for path in season)


def test_nothing_acts_while_the_place_is_locked(
    controller: WindowController, season: list[Path], qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    syncs = controller.review_screen.syncs
    syncs.pick("sync")
    first = cards(controller)["01  Episode One"]
    monkeypatch.setattr(controller.run, "locked_paths", lambda: set(season))
    syncs.act(first["key"], first["rows"][0]["id"])
    syncs.shift_every(True)
    syncs.accept(first["key"])
    assert controller.workspace.batches.edits.files == {}
    controller.review_screen.refresh()
    read(controller, qtbot)
    assert (syncs.view["can_shift"], syncs.view["can_accept"]) == (False, False)


def test_a_place_with_nothing_to_review_says_so_and_one_with_no_sync_has_no_switch(
    controller: WindowController, season: list[Path], qtbot: QtBot
) -> None:
    review, syncs = controller.review_screen, controller.review_screen.syncs
    syncs.pick("sync")
    review.pick_place(str(season[1]))
    assert (syncs.mode, syncs.view["cards"]) == ("sync", [])
    assert syncs.view["empty"].endswith("is fine. Nothing needs review.")
    controller.set_subtitle_choice("sync", "")
    settle(controller, qtbot)
    read(controller, qtbot)
    assert (syncs.mode, syncs.view["switch"]) == ("lines", [])


def test_the_screen_goes_from_stretch_to_stretch_with_its_lines_tinted(
    load: Any, controller: WindowController, season: list[Path], qt_warnings: Any, qtbot: QtBot
) -> None:
    review, syncs = controller.review_screen, controller.review_screen.syncs
    load.window.setProperty("reviewShown", True)
    assert load() == []
    root = load.window.contentItem()
    _click(load.window, _visible(root, "segment_sync")[0])
    assert load() == []
    assert len(_visible(root, "syncAct")) >= 3
    _click(load.window, _visible(root, "syncShowLines")[0])
    assert load() == []
    assert syncs.mode == "lines"
    (text,) = _visible(root, "syncBarText")
    assert text.property("text").startswith("Stretch 1 of 2 · 12:00\N{EN DASH}14:00 · ")
    assert text.property("text").endswith("1.2 s early on the speech")
    assert _visible(root, "reviewSync") == []
    tinted = [row["start"] for row in review.view["rows"] if row.get("tinted")]
    assert tinted
    assert all(715 < start < 840 for start in tinted)
    (lines,) = _visible(root, "reviewLines")
    assert review.view["rows"][lines.property("current")]["start"] == tinted[0]
    # The place stays the season, and F7 goes on into the next episode and back.
    QTest.keyClick(load.window, Qt.Key.Key_F7)
    assert load() == []
    assert text.property("text").startswith("Stretch 2 of 2")
    QTest.keyClick(load.window, Qt.Key.Key_F7)
    assert load() == []
    assert review.path == str(season[2])
    assert review.place == "" or review.place == "s1"
    QTest.keyClick(load.window, Qt.Key.Key_F7, Qt.KeyboardModifier.ShiftModifier)
    assert load() == []
    assert (review.path, text.property("text")[:14]) == (str(season[0]), "Stretch 2 of 2")
    _click(load.window, _visible(root, "syncBarShift")[0])
    read(controller, qtbot)
    assert load() == []
    assert "Shifted +1.5 s" in text.property("text")
    assert syncs.next_stretch(False)
    assert review.path == str(season[0])
    assert qt_warnings() == []


def test_preview_and_jobs_open_the_sync_view(controller: WindowController, season: list[Path], qtbot: QtBot) -> None:
    review, syncs = controller.review_screen, controller.review_screen.syncs
    opened: list[bool] = []
    review.opened.connect(lambda: opened.append(True))
    syncs.open_file(str(season[4]))
    assert (syncs.mode, review.place, len(opened)) == ("sync", str(season[4]), 1)
    assert list(cards(controller)) == ["05  Episode Five"]
    syncs.job_files = lambda: [season[0], season[2]]
    syncs.open_job()
    assert (syncs.mode, review.place) == ("sync", "")
    assert len(cards(controller)) == 4


def test_a_shift_before_a_re_split_shows_the_synced_lines_read_only_until_apply(
    controller: WindowController, season: list[Path], qtbot: QtBot
) -> None:
    review, syncs = controller.review_screen, controller.review_screen.syncs
    controller.set_subtitle_choice("lines", Lines.BY_TIMING.value)
    settle(controller, qtbot)
    make_syncs(controller, ResultStore(results_dir()))
    controller.results_gone()
    read(controller, qtbot)
    syncs.pick("sync")
    first = cards(controller)["01  Episode One"]
    syncs.act(first["key"], first["rows"][0]["id"])
    read(controller, qtbot)
    assert cards(controller)["01  Episode One"]["line"] == "1 stretch shifted · re-split runs again at Apply"
    syncs.show_lines(first["key"], "shift:0")
    rows = review.view["rows"]
    assert all(row["readonly"] for row in rows)
    assert any(row.get("tinted") for row in rows)
    assert "at Apply" in review.view["sending"]
    # Ctrl+Z takes the shift back, though the finished lines are not made.
    review.undo()
    assert not controller.workspace.batches.edits.files


def test_a_shifted_subtitle_beside_the_video_is_saved_and_unsaved_again_by_undo(
    controller: WindowController, season: list[Path], qtbot: QtBot
) -> None:
    review, syncs = controller.review_screen, controller.review_screen.syncs
    recycled: list[Path] = []

    def recycle(paths: Sequence[Path]) -> None:
        for path in paths:
            path.unlink()
            recycled.append(path)

    review.recycle = recycle
    review.show_file(str(season[0]), 0)
    assert review.save(False)
    settle(controller, qtbot)
    read(controller, qtbot)
    first = cards_of(controller)["01  Episode One"]
    syncs.act(first["key"], first["rows"][0]["id"])
    read(controller, qtbot)
    review.pick_place(str(season[0]))
    syncs.pick("lines")
    assert review.view["save"] == "unsaved"
    assert review.save(False)
    assert len(recycled) == 1
    read(controller, qtbot)
    assert review.view["save"] == "saved"
    review.undo()
    read(controller, qtbot)
    assert review.view["save"] == "unsaved"


def cards_of(controller: WindowController) -> dict[str, dict[str, Any]]:
    """The cards from Lines: Sync picked for them."""
    controller.review_screen.syncs.pick("sync")
    return cards(controller)


def test_the_buttons_in_jobs_and_on_a_preview_card_lead_there_and_a_shift_clears_them(
    load: Any, controller: WindowController, season: list[Path], qt_warnings: Any, qtbot: QtBot
) -> None:
    syncs = controller.review_screen.syncs
    file = controller.workspace.current_files()[0]
    work = subtitle_work(file)
    assert work is not None
    job = subtitle_job(file, work)
    job.shifted = controller.workspace.shifted
    job.finish(JobResult(()), 2.0)
    controller.jobs._progress = job  # the job the drawer shows once it ended
    controller.jobs.sync_accepted()
    load.window.setProperty("drawerOpen", True)
    assert load() == []
    root = load.window.contentItem()
    (button,) = _visible(root, "reviewJobSync")
    assert button.property("text") == "Review sync (1)"
    _click(load.window, button)
    read(controller, qtbot)
    assert load() == []
    assert (syncs.mode, controller.review_screen.path) == ("sync", str(season[0]))
    assert load.window.property("reviewShown")

    syncs.shift_every(False)
    read(controller, qtbot)
    assert load() == []
    assert controller.jobs.sync_files() == []
    assert _visible(root, "reviewJobSync") == []

    load.window.setProperty("drawerOpen", False)
    load.window.setProperty("reviewShown", False)
    load.window.setProperty("place", "preview")
    assert load() == []
    third = next(n for n, row in enumerate(controller.preview["rows"]) if row.get("path") == str(season[2]))
    _click(load.window, _visible(root, "expand")[third])
    assert load() == []
    _click(load.window, _visible(root, "showSync")[0])
    read(controller, qtbot)
    assert load() == []
    assert (syncs.mode, controller.review_screen.place) == ("sync", str(season[2]))
    assert qt_warnings() == []


def test_a_row_edited_before_a_shift_and_a_re_split_shows_no_change_of_its_end() -> None:
    edit = MovedEdit((Anchor(23.0, 25.0, "Two."),), (Cue(23.0, 25.0, "Mine."),), 3.0)
    (row,) = line_rows(lay([Cue(23.7, 25.7, "Two.")], [edit]), ())
    assert (row["edited"], row["text"], row["moved"]) == (True, "Mine.", "")
