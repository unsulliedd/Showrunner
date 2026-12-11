"""The Review screen: a finished subtitle's lines laid with the user's edits, the line actions through one object, the
edit as a planned change, and the screen drawn."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from pytestqt.qtbot import QtBot

from showrunner.app.jobs.results import ResultStore
from showrunner.app.library.library import Library
from showrunner.app.storage.paths import results_dir
from showrunner.core.cue import Cue, write_cues
from showrunner.stages.subtitles.edits import Decline
from showrunner.stages.subtitles.sync import SyncReport
from showrunner.stages.subtitles.timing import Fix, write_fixes
from showrunner.ui.i18n.catalog import tr
from showrunner.ui.quick.window import WindowController

from .conftest import program_statuses, with_engines
from .test_choices import open_season, settle
from .test_discard import _evaluate, _named
from .test_name_rows import _visible
from .test_sync_review import first_file

CUES = [Cue(1.0, 2.0, "One."), Cue(2.1, 2.4, "Two words here"), Cue(4.0, 6.0, "Three.")]


@pytest.fixture
def controller(qapp: QApplication) -> Iterator[WindowController]:
    """With an engine for every kind of work, so the plans carry finished subtitles; `load` draws this one."""
    controller = WindowController(statuses=program_statuses, make_pipeline=with_engines)
    yield controller
    controller.deleteLater()


def made(controller: WindowController, library: Library, qtbot: QtBot, tmp_path: Path) -> Path:
    """A season whose first file's subtitle has been made: its steps' result kept with three lines."""
    open_season(controller, library, qtbot)
    controller.set_subtitle_choice("output", "new-file")
    controller.set_subtitle_choice("sync", "ffsubsync")
    settle(controller, qtbot)
    file, work = first_file(controller)
    store = ResultStore(tmp_path / "results")
    controller.review_screen._results = lambda: store
    result = store.final(work, work.finished[0])
    result.parent.mkdir(parents=True, exist_ok=True)
    write_cues(result, CUES)
    return file.item.file.path


def held(controller: WindowController) -> tuple:
    files = controller.workspace.batches.edits.files
    return next(iter(files.values())).edits if files else ()


def texts(controller: WindowController) -> list[str]:
    return [row["text"] for row in controller.review_screen.view["rows"] if row["kind"] == "line"]


def test_an_edit_shows_on_the_screen_is_planned_and_undone(
    controller: WindowController, library: Library, qtbot: QtBot, tmp_path: Path
) -> None:
    path = made(controller, library, qtbot, tmp_path)
    review = controller.review_screen
    opened: list[bool] = []
    review.opened.connect(lambda: opened.append(True))
    review.open(str(path), 1)
    assert opened == [True]
    view = review.view
    assert texts(controller) == ["One.", "Two words here", "Three."]
    assert [r["look"] != "" for r in view["rows"] if r["kind"] == "line"] == [False, True, False]
    assert {f["key"]: f["label"] for f in view["filters"]}["look"] == "Needs a look 1"
    review.edit(0, "Uno.")
    assert texts(controller) == ["Uno.", "Two words here", "Three."]
    assert review.view["rows"][0]["edited"]
    settle(controller, qtbot)
    _, work = first_file(controller)
    assert work.finished[0].edits  # a planned change until Apply
    review.move_end(1, True)
    assert review.view["rows"][1]["end"] == "0:02.5"
    review.undo()
    review.undo()
    assert texts(controller) == ["One.", "Two words here", "Three."]
    review.redo()
    assert texts(controller)[0] == "Uno."
    review.revert_place()
    assert not review.view["edited"]


def test_f8_and_the_filters_find_the_lines_that_need_a_look(
    controller: WindowController, library: Library, qtbot: QtBot, tmp_path: Path
) -> None:
    path = made(controller, library, qtbot, tmp_path)
    review = controller.review_screen
    review.open(str(path), -1)
    assert review.next_look(0, True) == 1
    assert review.next_look(1, True) == 1
    review.filter = "look"
    assert [r["text"] for r in review.view["rows"]] == ["Two words here"]
    review.merge(1)
    assert review.view["rows"] == []
    review.filter = "edited"
    assert [r["text"] for r in review.view["rows"]] == ["Two words here\nThree."]


def test_the_screen_draws_from_its_tab_without_warnings(
    load: Any, controller: WindowController, library: Library, qtbot: QtBot, tmp_path: Path, qt_warnings: Any
) -> None:
    load()
    path = made(controller, library, qtbot, tmp_path)
    controller.review_screen.open(str(path), 1)
    qtbot.waitUntil(lambda: load.window.property("reviewShown") is True)
    assert load() == []
    controller.review_screen.edit(0, "Uno.")
    assert load() == []
    load.window.setProperty("reviewShown", False)
    assert load() == []
    assert qt_warnings() == []


def test_a_doubt_the_meaning_pairs_set_aside_is_a_faint_note_on_the_screen(
    load: Any,
    controller: WindowController,
    library: Library,
    qtbot: QtBot,
    tmp_path: Path,
    qt_warnings: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    load()
    path = made(controller, library, qtbot, tmp_path)
    report = SyncReport("lapse", 3.2, 1.0, 0.54, 3.2, in_sync=False, needs_review=False, doubt_set_aside=True)
    monkeypatch.setattr(ResultStore, "sync_report", lambda self, plan, finished: report)
    controller.review_screen.open(str(path), 1)
    qtbot.waitUntil(lambda: load.window.property("reviewShown") is True)
    assert load() == []
    note = "lapse doubted it (score 0.54); the meaning pairs agree"
    assert (controller.review_screen.view["sync"], controller.review_screen.view["doubt"]) == ("", note)
    (shown,) = _visible(load.window.contentItem(), "reviewDoubt")
    assert shown.property("text") == note
    assert qt_warnings() == []


def test_a_decline_in_the_lines_panel_goes_into_the_layer_the_review_screen_reads(
    controller: WindowController, library: Library, qtbot: QtBot, tmp_path: Path
) -> None:
    path = made(controller, library, qtbot, tmp_path)
    controller.show_place("subtitles")
    controller.lines_panel.decline("Hearing impaired", "[door]", True)
    (held,) = controller.workspace.batches.edits.files.values()
    assert held.declines == {Decline("Hearing impaired", "[door]")}
    controller.review_screen.open(str(path), -1)
    controller.review_screen.undo()  # one history per file, whichever view made the change
    assert controller.workspace.batches.edits.files == {}


def test_the_keys_move_edit_nudge_find_delete_and_undo(
    load: Any, controller: WindowController, library: Library, qtbot: QtBot, tmp_path: Path
) -> None:
    load()
    path = made(controller, library, qtbot, tmp_path)
    review = controller.review_screen
    review.open(str(path), -1)
    assert load() == []
    window = load.window
    lines = _named(window, "reviewLines")
    screen = lines  # the list keeps the selected row and the one being edited
    _evaluate(lines, "forceActiveFocus()")
    QTest.keyClick(window, Qt.Key.Key_Delete)
    qtbot.waitUntil(lambda: len(texts(controller)) == 2)
    QTest.keyClick(window, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    qtbot.waitUntil(lambda: len(texts(controller)) == 3)
    QTest.keyClick(window, Qt.Key.Key_F8)
    qtbot.waitUntil(lambda: screen.property("current") == 1)
    QTest.keyClick(window, Qt.Key.Key_Up)
    QTest.keyClick(window, Qt.Key.Key_Right, Qt.KeyboardModifier.AltModifier)
    # 2.1 less the gap leaves room for 0.02 s only.
    qtbot.waitUntil(lambda: any(c.end == 2.02 for e in held(controller) for c in e.lines))
    QTest.keyClick(window, Qt.Key.Key_Return)
    qtbot.waitUntil(lambda: screen.property("editingIndex") == 0)
    QTest.keyClick(window, Qt.Key.Key_Exclam)
    QTest.keyClick(window, Qt.Key.Key_Return)
    qtbot.waitUntil(lambda: texts(controller)[0] == "One.!")
    assert screen.property("current") == 0  # the list keeps its place
    # The editor gives the keys back once the edit is kept: Delete reaches the list, not the hidden editor.
    QTest.keyClick(window, Qt.Key.Key_Delete)
    qtbot.waitUntil(lambda: len(texts(controller)) == 2)
    # With the keyboard back on the list while a line is edited, Esc still drops and Enter still keeps.
    before = texts(controller)
    for key in (Qt.Key.Key_Escape, Qt.Key.Key_Return):
        QTest.keyClick(window, Qt.Key.Key_Return)
        qtbot.waitUntil(lambda: screen.property("editingIndex") == 0)
        QTest.keyClick(window, Qt.Key.Key_Question)
        _evaluate(lines, "forceActiveFocus()")
        QTest.keyClick(window, key)
        qtbot.waitUntil(lambda: screen.property("editingIndex") == -1)
    qtbot.waitUntil(lambda: texts(controller) == [before[0] + "?", *before[1:]])
    assert load() == []


def test_an_edit_on_another_file_keeps_the_screen_on_that_file(
    controller: WindowController, library: Library, qtbot: QtBot, tmp_path: Path
) -> None:
    made(controller, library, qtbot, tmp_path)
    second = controller.workspace.current_files()[1]
    work = second.plan_for("subtitles").plan
    store = controller.review_screen._results()
    result = store.final(work, work.finished[0])
    result.parent.mkdir(parents=True, exist_ok=True)
    write_cues(result, CUES)
    review = controller.review_screen
    review.open(str(second.item.file.path), -1)
    title = review.view["head"]["title"]
    review.edit(0, "Uno.")
    settle(controller, qtbot)
    assert (review.view["head"]["title"], texts(controller)[0]) == (title, "Uno.")


def test_the_lines_panel_shows_the_made_subtitle_with_the_same_actions_and_history(
    load: Any, controller: WindowController, library: Library, qtbot: QtBot, tmp_path: Path
) -> None:
    load()
    path = made(controller, library, qtbot, tmp_path)
    load.window.setProperty("place", "subtitles")
    controller.show_place("subtitles")
    qtbot.waitUntil(lambda: controller.lines_panel.view.get("finished") is True)
    assert [r["text"] for r in controller.lines_panel.view["rows"]] == ["One.", "Two words here", "Three."]
    controller.lines_actions.edit(0, "Uno.")
    qtbot.waitUntil(lambda: controller.lines_panel.view["rows"][0]["text"] == "Uno.")
    controller.review_screen.open(str(path), -1)
    assert texts(controller)[0] == "Uno."
    controller.review_screen.undo()  # the change made in Lines, undone from Review
    qtbot.waitUntil(lambda: controller.lines_panel.view["rows"][0]["text"] == "One.")
    assert load() == []


def test_the_lines_are_a_table_whose_dividers_size_the_columns_and_are_kept(
    load: Any, controller: WindowController, library: Library, qtbot: QtBot, tmp_path: Path
) -> None:
    load()
    path = made(controller, library, qtbot, tmp_path)
    review = controller.review_screen
    review.open(str(path), -1)
    assert load() == []
    lines = _named(load.window, "reviewLines")

    def columns() -> dict[str, int]:
        return {k: int(v) for k, v in _evaluate(lines, "columns").toVariant().items() if v}

    found = columns()
    assert set(found) == {"start", "end", "duration", "reference", "finished", "quality"}
    assert abs(found["reference"] - found["finished"]) <= 1  # shared equally until moved
    assert sum(found.values()) == _evaluate(lines, "room")
    # What the divider right of the reference does when dragged 100 px right and let go.
    _evaluate(lines, "moved('reference', edge('reference') + 100)")
    _evaluate(lines, "save()")
    qtbot.waitUntil(lambda: columns()["reference"] > found["reference"])
    assert columns()["finished"] < found["finished"]
    assert sum(columns().values()) == sum(found.values())  # the reference and the text share the same room
    assert "reference" in controller.line_columns()
    row = review.view["rows"][0]
    assert (row["time"], row["end"], row["duration"]) == ("0:01.0", "0:02.0", "1.0 s")


def test_a_file_whose_subtitle_is_not_made_shows_no_count_rather_than_zero(
    controller: WindowController, library: Library, qtbot: QtBot, tmp_path: Path
) -> None:
    path = made(controller, library, qtbot, tmp_path)
    review = controller.review_screen
    review.open(str(path), -1)
    counts = {row["id"]: row["count"] for row in review.view["places"]}
    assert counts[str(path)] == "1"
    others = [count for place, count in counts.items() if place not in ("", str(path))]
    assert others
    assert set(others) == {tr("review.no_count")}


def test_times_show_the_hour_only_for_a_file_an_hour_or_longer() -> None:
    from showrunner.ui.quick.review import line_clock

    assert (line_clock(35.04, False), line_clock(605.0, False)) == ("0:35.0", "10:05.0")
    assert (line_clock(35.0, True), line_clock(3725.4, True)) == ("0:00:35.0", "1:02:05.4")


def test_pills_of_several_subtitles_in_one_language_say_what_sets_each_apart() -> None:
    from showrunner.core.language import Language
    from showrunner.ui.quick.lines import Shown, _labels

    names = ["Show - 101 - Pilot.tr.srt", "Show - 101 - Pilot_cleaned.tr.srt", "Show - 101 - Pilot_cleaned (2).tr.srt"]
    every = [Shown("TUR", n, Language("tur"), path=Path(n)) for n in names]
    assert _labels(every) == ["TUR", "TUR · _cleaned", "TUR · _cleaned (2)"]
    assert _labels(every[:1]) == ["TUR"]


def test_the_first_tables_widths_are_retired_so_they_cannot_return(tmp_path: Path) -> None:
    import json

    from showrunner.app.settings.app_settings import load_settings

    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"format": 1, "line_columns": {"reference": 120}}), encoding="utf-8")
    loaded = load_settings(path)
    assert (loaded.value.line_widths, loaded.warnings) == ({}, [])


def test_the_lines_picker_leaves_out_the_apps_own_results_so_one_source_is_one_pill(
    controller: WindowController, library: Library, qtbot: QtBot, tmp_path: Path
) -> None:
    from dataclasses import replace

    from showrunner.core.language import Language
    from showrunner.core.media import SubtitleFile
    from showrunner.ui.quick.lines import shown_in

    made(controller, library, qtbot, tmp_path)
    item = controller.workspace.items[0]
    assert controller.lines_panel._results(item) == ("_cleaned", "_ai")
    original = tmp_path / "Show - S01E01.tr.srt"
    results = [tmp_path / "Show - S01E01_cleaned.tr.srt", tmp_path / "Show - S01E01_cleaned (2).tr.srt"]
    beside = replace(item, subtitles=tuple(SubtitleFile(p, Language("tur")) for p in [original, *results]))
    paired = [s for s in shown_in(beside, controller.lines_panel._results(item)) if s.path is not None]
    assert [s.path for s in paired] == [original]
    assert len([s for s in shown_in(beside) if s.path is not None]) == 3  # every file, as the rule editor tests with


def timed(controller: WindowController, library: Library, qtbot: QtBot, tmp_path: Path) -> Path:
    """A season whose first file's Timing row fixes and whose subtitle is made: the second line's end was moved from
    2.4 to 3.1 by the step, the third is still too short."""
    open_season(controller, library, qtbot)
    controller.set_subtitle_choice("output", "new-file")
    controller.set_subtitle_choice("sync", "ffsubsync")
    controller.set_subtitle_choice("timing", "fix")
    settle(controller, qtbot)
    file, work = first_file(controller)
    store = ResultStore(tmp_path / "results")
    controller.review_screen._results = lambda: store
    finished = work.finished[0]
    assert finished.steps[-1].kind.value == "timing"
    result = store.final(work, finished)
    result.parent.mkdir(parents=True, exist_ok=True)
    write_cues(result, [Cue(1.0, 2.0, "One."), Cue(2.1, 3.1, "Two words here"), Cue(4.0, 4.4, "Three.")])
    write_fixes(result, [Fix(1, 2.1, "Two words here", 2.4, 3.1)])
    return file.item.file.path


def test_a_timing_fix_shows_its_size_is_declined_and_accepted_and_fix_timing_moves_the_rest(
    controller: WindowController, library: Library, qtbot: QtBot, tmp_path: Path
) -> None:
    review = controller.review_screen
    review.open(str(timed(controller, library, qtbot, tmp_path)), -1)
    rows = [r for r in review.view["rows"] if r["kind"] == "line"]
    assert [(r["fix"], r["moved"]) for r in rows] == [(False, ""), (True, "+0.70 s"), (False, "")]
    assert [s["text"] for s in review.view["strip"]] == [
        "0 too fast",
        f"1 too short {tr('status.separator')} 1 fixable",
        "0 overlaps",
    ]
    review.decline_timing(1, True)
    rows = [r for r in review.view["rows"] if r["kind"] == "line"]
    assert (rows[1]["fix"], rows[1]["fix_declined"], rows[1]["edited"], rows[1]["moved"]) == (
        True,
        True,
        False,
        "+0.70 s",
    )
    assert rows[1]["end"] == "0:02.4"
    review.decline_timing(1, False)
    assert held(controller) == ()
    assert review.fix_timing(False) == {"text": "Moved the end of 1 line.", "warn": False}
    assert [e.lines[0].end for e in held(controller)] == [5.0]
    review.undo()
    assert held(controller) == ()
    review.stretch(2)  # 6 characters at 25 a second: already readable
    assert held(controller) == ()


def test_save_writes_the_file_replaces_its_own_and_keeps_one_changed_by_hand(
    controller: WindowController, library: Library, qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = made(controller, library, qtbot, tmp_path)
    monkeypatch.chdir(tmp_path)  # the library's paths are relative, and Save writes beside the video
    path.parent.mkdir(parents=True)
    # The plan looks a written file up in the app's own store, so the made result lies there.
    store = ResultStore(results_dir())
    controller.review_screen._results = lambda: store
    _, work = first_file(controller)
    result = store.final(work, work.finished[0])
    result.parent.mkdir(parents=True, exist_ok=True)
    write_cues(result, CUES)
    controller.workspace.replan()
    review = controller.review_screen
    review.recycle = lambda paths: [p.unlink() for p in paths]
    review.open(str(path), -1)

    def state() -> str:
        settle(controller, qtbot)
        review.refresh()
        return review.view["save"]

    def saved() -> Path:
        assert state() == "unsaved"
        review.save(False)
        qtbot.waitUntil(lambda: state() == "saved")
        return max(path.parent.glob("*.srt"), key=lambda p: p.stat().st_mtime_ns)

    review.edit(0, "Uno.")
    first = saved()
    assert "Uno." in first.read_text(encoding="utf-8-sig")
    review.edit(0, "Eins.")
    assert saved() == first
    assert "Eins." in first.read_text(encoding="utf-8-sig")
    by_hand = "\n".join(["1", "00:00:01,000 --> 00:00:02,000", "By hand.", ""])
    first.write_text(by_hand, encoding="utf-8")
    review.edit(0, "Un.")
    numbered = saved()
    assert numbered != first
    assert "(2)" in numbered.name
    # Straight after an edit, before the new plan arrives.
    review.edit(0, "Une.")
    assert review.view["save"] == "unsaved"
    assert "changed by another program" in review.save(False)
    assert "By hand." in first.read_text(encoding="utf-8")


def test_the_word_gaps_cut_a_two_row_line_where_clicked(
    load: Any, controller: WindowController, library: Library, qtbot: QtBot, tmp_path: Path
) -> None:
    load()
    path = made(controller, library, qtbot, tmp_path)
    controller.review_screen.open(str(path), -1)
    assert load() == []
    gaps = _named(load.window, "wordGaps")
    _evaluate(gaps, 'ask("split", 1, "Two\nwords here")')
    qtbot.waitUntil(lambda: gaps.property("opened"))
    assert _evaluate(gaps, "words.map(w => w.end).join()") == "3,9,14"
    _evaluate(gaps, 'picked("split", 1, 9)')
    qtbot.waitUntil(lambda: len(texts(controller)) == 4)
    assert load() == []


def test_ctrl_s_keeps_the_line_being_typed_and_saves(
    load: Any,
    controller: WindowController,
    library: Library,
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    load()
    path = made(controller, library, qtbot, tmp_path)
    monkeypatch.chdir(tmp_path)
    path.parent.mkdir(parents=True)
    controller.review_screen.open(str(path), -1)
    assert load() == []
    window = load.window
    _evaluate(_named(window, "reviewLines"), "forceActiveFocus()")
    QTest.keyClick(window, Qt.Key.Key_Return)
    QTest.keyClick(window, Qt.Key.Key_Exclam)
    QTest.keyClick(window, Qt.Key.Key_Return)
    qtbot.waitUntil(lambda: texts(controller)[0] == "One.!")
    QTest.keyClick(window, Qt.Key.Key_Return)
    QTest.keyClick(window, Qt.Key.Key_Question)
    QTest.keyClick(window, Qt.Key.Key_S, Qt.KeyboardModifier.ControlModifier)
    qtbot.waitUntil(lambda: any("One.!?" in f.read_text(encoding="utf-8-sig") for f in path.parent.glob("*.srt")))
    assert load() == []
