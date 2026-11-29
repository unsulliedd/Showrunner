"""The cleanup rule editor's languages, examples, underlined matches, subtitles to test with, imports that replace rules
of the same name, and the ways to open it."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from pytestqt.qtbot import QtBot

from showrunner.app.rules import RuleStore as Store
from showrunner.core.cue import Cue
from showrunner.core.language import Language
from showrunner.tools.cleanit import OCR_EXTRA, RuleDef, RuleKind, RuleSet
from showrunner.ui.quick.cleanup_editor import CleanupEditor
from showrunner.ui.quick.languages import LanguagePicker
from showrunner.ui.quick.window import WindowController

from .test_cleanup import files_under_tmp, season_with_files  # noqa: F401  # the fixture, autouse there and here
from .test_qml import _item


def own_set(tmp_path: Path, *rules: RuleDef, picker: LanguagePicker | None = None, **kwargs: Any) -> CleanupEditor:
    store = Store(lambda: tmp_path / "rules")
    store.save(RuleSet("mine", rules or (RuleDef("cats", ("cat",), RuleKind.TEXT, replacement="dog"),)))
    editor = CleanupEditor(kwargs.pop("loaded", lambda _key: None), lambda: False, rules=store, picker=picker, **kwargs)
    editor.open("mine")
    return editor


def test_languages_are_chosen_with_the_picker_and_taken_out_as_chips(tmp_path: Path) -> None:
    picker = LanguagePicker()
    opened: list[int] = []
    picker.opened.connect(lambda: opened.append(1))
    editor = own_set(tmp_path, picker=picker)
    editor.pick_language()
    assert opened == [1]
    picker.applied.emit("cleanup-rule", "tr")
    picker.applied.emit("cleanup-rule", "tur")  # the same language written another way is not added twice
    picker.applied.emit("wanted", "de")  # an answer for another part of the window
    picker.applied.emit("cleanup-rule", "pt-BR")
    assert editor.view["rule"]["languages"] == [
        {"tag": "tr", "name": "Turkish"},
        {"tag": "pt-BR", "name": "Portuguese (Brazil)"},
    ]
    file = tmp_path / "rules" / "cleanit-mine.yml"
    assert "pt-BR" in file.read_text(encoding="utf-8")
    editor.remove_language(0)
    editor.remove_language(0)
    assert editor.view["rule"]["languages"] == []  # every language again
    assert "languages" not in file.read_text(encoding="utf-8")


def test_a_tag_that_is_no_language_still_shows_so_it_can_be_taken_out(tmp_path: Path) -> None:
    editor = own_set(tmp_path, RuleDef("r", ("x",), RuleKind.TEXT, replacement="", languages=("tr", "zz-bad-")))
    assert [chip["tag"] for chip in editor.view["rule"]["languages"]] == ["tr", "zz-bad-"]
    editor.remove_language(1)
    assert [chip["tag"] for chip in editor.view["rule"]["languages"]] == ["tr"]
    assert "zz-bad-" not in (tmp_path / "rules" / "cleanit-mine.yml").read_text(encoding="utf-8")


def test_examples_are_added_edited_and_removed(tmp_path: Path) -> None:
    editor = own_set(tmp_path)
    file = tmp_path / "rules" / "cleanit-mine.yml"
    editor.add_example()
    assert editor.view["rule"]["examples"] == [{"before": "", "after": ""}]
    editor.set_example(0, "before", "a cat")
    editor.set_example(0, "after", "a dog")
    editor.set_example(0, "other", "ignored")
    assert editor.view["rule"]["examples"] == [{"before": "a cat", "after": "a dog"}]
    assert "a cat: a dog" in file.read_text(encoding="utf-8")
    editor.select_rule(0)
    assert editor.view["test"]["sample"] == "a cat"  # the test starts from the examples
    editor.remove_example(0)
    assert editor.view["rule"]["examples"] == []
    assert "a cat" not in file.read_text(encoding="utf-8")


def test_the_test_underlines_what_the_rule_matches(tmp_path: Path) -> None:
    editor = own_set(tmp_path)
    editor.set_sample("a cat & <b>\nanother cat\n\nnone")
    first, second = editor.view["test"]["rows"]
    assert first["before"] == "a <u>cat</u> &amp; &lt;b&gt; ⏎ another <u>cat</u>"
    assert second["before"] == "none"


def test_any_subtitle_of_the_batch_can_be_the_test(tmp_path: Path) -> None:
    lines = {
        "": ([Cue(1, 2, "a cat")], Language("eng"), "E01.srt"),
        "two": ([Cue(1, 2, "no"), Cue(3, 4, "cat")], Language("eng"), "E02.srt"),
    }
    editor = own_set(
        tmp_path,
        loaded=lambda key: lines.get(key, lines[""]),
        subtitles=lambda: [("one", "E01 · tr"), ("two", "E02 · tr")],
    )
    editor.set_source("subtitle")
    test = editor.view["test"]
    assert [s["text"] for s in test["subtitles"]] == ["E01 · tr", "E02 · tr"]
    assert test["subtitle"] == "E01.srt"  # the one the Lines panel shows, until another is chosen
    editor.set_subtitle("two")
    test = editor.view["test"]
    assert (test["subtitle"], len(test["rows"])) == ("E02 · tr", 2)
    assert test["summary"].endswith("in E02.srt")


def test_an_import_replaces_rules_of_the_same_name_and_says_so_first(tmp_path: Path) -> None:
    store = Store(lambda: tmp_path / "rules")
    store.save(RuleSet("Mine", (RuleDef("colour", ("old",), RuleKind.TEXT, replacement="x", priority=2),)))
    store.save(RuleSet(OCR_EXTRA, (RuleDef("WholeLines: H ey.", ("H ey.",), RuleKind.TEXT, replacement="Hey."),)))
    source = tmp_path / "rules.csv"
    source.write_text(
        "Category,Find,ReplaceWith,Description,Active,Type\nmine,colour,color,,true,CaseInsensitive\n"
        "mine,grey,gray,,true,CaseInsensitive\n",
        encoding="utf-8",
    )
    editor = CleanupEditor(lambda _key: None, lambda: False, rules=store)
    editor.read_import(source)
    (shown,) = editor.view["preview"]["sets"]
    assert (shown["name"], shown["replaces"]) == ("mine", "replaces 1 rule of the same name")
    editor.confirm_import()
    mine = store.book().sets["Mine"]  # the set already there, in whatever case it was named
    assert [(r.name, r.patterns, r.priority) for r in mine.rules] == [
        ("colour", ("colour",), 2),
        ("grey", ("grey",), 0),
    ]
    assert "mine" not in store.book().sets

    ocr = tmp_path / "eng_OCRFixReplaceList.xml"
    ocr.write_text('<OCRFixReplaceList><WholeLines><Line from="H ey." to="Hey." /></WholeLines></OCRFixReplaceList>')
    editor.read_import(ocr)
    assert editor.view["preview"]["ocr_replaces"] == "replaces 1 rule of the same name"
    editor.confirm_import()
    (fix,) = store.book().sets[OCR_EXTRA].rules
    assert fix.flags == ("multiline",)  # the old rule is refreshed to match each line


def test_the_lines_panel_offers_every_subtitle_of_the_batch(
    controller: WindowController, library: Any, qtbot: QtBot, tmp_path: Path
) -> None:
    season_with_files(controller, library, qtbot, tmp_path)
    panel = controller.lines_panel
    subtitles = panel.subtitles()
    assert all(Path(key.split("\n")[0]).stem in name for key, name in subtitles)
    assert len({name for _key, name in subtitles}) == len(subtitles)  # no two alike
    read = {found[2] for key, _name in subtitles if (found := panel.loaded(key)) is not None}
    assert len(read) >= 2  # the files beside other videos than the one shown
    assert panel.loaded("gone\n0") == panel.loaded()  # a key no longer there falls back to the shown one


def test_the_palette_and_the_cleanup_row_open_the_editor(
    controller: WindowController, library: Any, qtbot: QtBot
) -> None:
    opened: list[str] = []
    controller.cleanup_editor.opened.connect(lambda: opened.append(controller.cleanup_editor.view["set"]["name"]))
    controller.palette_query = "cleanup rules"
    assert controller.palette[0]["key"] == "cleanup_rules"
    controller.palette_run("action", "cleanup_rules")  # with no batch open too
    assert len(opened) == 1
    controller.edit_rule_sets("tidy")
    assert opened[-1] == "tidy"


def test_the_editor_draws_its_new_parts_without_warnings(
    load: Any, controller: WindowController, library: Any, qt_warnings: Any, qtbot: QtBot, tmp_path: Path
) -> None:
    load()
    season_with_files(controller, library, qtbot, tmp_path)
    load.window.setProperty("place", "subtitles")
    editor = controller.cleanup_editor
    editor.open("no-sdh")
    editor.duplicate_set("mine")
    editor.add_example()
    editor.set_example(0, "before", "(DOOR SLAMS)")
    editor.set_subtitle(editor.view["test"]["subtitles"][-1]["key"])
    assert load() == []
    editor.pick_language()
    assert load() == []
    controller.language_picker.applied.emit("cleanup-rule", "tr")
    assert load() == []
    assert qt_warnings() == []


def test_where_a_rule_matches_and_its_flags_are_set_in_the_form(tmp_path: Path) -> None:
    editor = own_set(tmp_path, RuleDef("r", ("hey",), RuleKind.TEXT, replacement="Hey", flags=("dotall",)))
    rule = editor.view["rule"]
    assert (rule["match"], rule["ignorecase"], rule["multiline"], rule["flags"]) == ("contains", False, False, "dotall")
    editor.set_field("match", "exact")
    editor.set_flag("ignorecase", True)
    editor.set_flag("multiline", True)
    editor.set_flag("verbose", True)  # not one the form switches
    editor.set_sample("x\nHEY")
    assert editor.view["test"]["rows"][0]["before"] == "x ⏎ <u>HEY</u>"
    text = (tmp_path / "rules" / "cleanit-mine.yml").read_text(encoding="utf-8")
    assert "match: exact" in text
    assert "- multiline" in text
    assert "verbose" not in text
    editor.set_flag("ignorecase", False)
    assert editor.view["rule"]["ignorecase"] is False


def test_two_spaces_in_a_test_line_both_show(tmp_path: Path) -> None:
    editor = own_set(tmp_path)
    editor.set_sample("a  cat")
    assert editor.view["test"]["rows"][0]["before"] == "a &nbsp;<u>cat</u>"


def test_the_test_is_made_taller_and_shorter_with_the_bar_above_it(
    load: Any, controller: WindowController, qtbot: QtBot
) -> None:
    load()
    controller.cleanup_editor.open("no-sdh")
    assert load() == []
    root = load.window.contentItem()
    split, test = _item(root, "cleanupTestSplit"), _item(root, "cleanupTest")
    start = test.height()
    split.forceActiveFocus()
    QTest.keyClick(load.window, Qt.Key.Key_Up)
    load()
    assert test.height() > start  # up moves the bar up, so the test below grows
    for _ in range(100):
        QTest.keyClick(load.window, Qt.Key.Key_Down)
    load()
    assert test.height() == start / 2  # never shorter than half its first height
