"""The Subtitles place: its rows show the place's subtitle settings with where each value comes from, the row menu
follows the parent again or makes "as it is" the place's own value, and the file list names each file's work. Work no
engine can do is left out and said so, in the tab and in Preview."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

from PySide6.QtCore import QMetaObject
from PySide6.QtQuick import QQuickItem
from pytestqt.qtbot import QtBot

from showrunner.app.library.library import Library
from showrunner.core.track import TrackKind
from showrunner.tools.dependencies.detect import DependencyStatus, State
from showrunner.tools.sync import FfsubsyncAdapter
from showrunner.ui.quick.window import WindowController

from .conftest import neutral_library, program_statuses
from .test_choices import open_season, settle


def row(controller: WindowController, key: str) -> dict[str, Any]:
    return next(r for r in controller.subtitles["rows"] if r["key"] == key)


def add_language(controller: WindowController, tag: str) -> None:
    controller.pick_wanted_language()
    controller.language_picker.set_typed(tag)
    controller.language_picker.apply()


def test_a_show_s_settings_reach_its_season_marked_and_the_season_overrides_them(
    engines: WindowController, library: Library, qtbot: QtBot
) -> None:
    controller = engines
    open_season(controller, library, qtbot)
    season = controller.tree.index_of(str(library.items[2].file.path)).parent()
    controller.select(season.parent())
    controller.set_subtitle_choice("sync", "alass")
    add_language(controller, "de")
    settle(controller, qtbot)
    assert controller.subtitles["title"] == "Subtitles in this show"
    assert controller.subtitles["follow"] == ""  # the show has nothing above it to follow
    controller.select(season)
    settle(controller, qtbot)
    assert controller.subtitles["title"] == "Subtitles in this season"
    assert (row(controller, "sync")["value"], row(controller, "sync")["received"]) == ("alass", True)
    assert controller.field_marks["subtitles.sync"] == {"from": "From the show", "over": ""}
    (german,) = row(controller, "wanted")["items"]
    assert (german["label"], german["off"], german["mark"]["from"]) == ("DEU", False, "From the show")
    # Every episode gets a German subtitle, translated from its reference.
    assert controller.workspace_tabs[2]["key"] == "subtitles"
    assert controller.workspace_tabs[2]["count"] > 0
    plan = controller.subtitles["files"][0]["plan"]
    assert [(p["code"], p["steps"]) for p in plan] == [("DEU", "translate")]

    # The season says no to German for itself, and picks its own engine.
    controller.toggle_subtitle_item("wanted", "de")
    controller.set_subtitle_choice("sync", "ffsubsync")
    settle(controller, qtbot)
    (german,) = row(controller, "wanted")["items"]
    assert (german["off"], german["mark"]["over"]) == (True, "Overrides the show")
    assert controller.field_marks["subtitles.sync"] == {"from": "", "over": "Overrides the show"}
    # No work is planned: the Turkish file beside the video is not added, and the row says so.
    assert [(p["code"], p["steps"], p["cannot"]) for p in controller.subtitles["files"][0]["plan"]] == [
        ("TUR", "", "Beside the video, not added · Add it on Tracks")
    ]
    assert controller.subtitles["follow"] == "Follow the show again"

    # The row menu: follow the show again, or "as it is" as the season's own value.
    controller.follow_subtitles("sync")
    assert (row(controller, "sync")["value"], row(controller, "sync")["own"]) == ("alass", False)
    controller.subtitles_as_it_is("sync")
    assert (row(controller, "sync")["value"], row(controller, "sync")["own"]) == ("", True)
    controller.toggle_subtitle_item("wanted", "de")
    assert row(controller, "wanted")["items"][0]["off"] is False
    controller.subtitles_as_it_is("wanted")
    assert row(controller, "wanted")["items"][0]["off"] is True
    # Discard changes takes every own value away.
    controller.discard_changes()
    settle(controller, qtbot)
    assert row(controller, "sync")["value"] == "alass"
    assert row(controller, "wanted")["items"][0]["off"] is False


def test_review_shows_the_subtitles_group_with_counts_that_add_up(
    engines: WindowController, library: Library, qtbot: QtBot
) -> None:
    controller = engines
    open_season(controller, library, qtbot)
    add_language(controller, "de")
    settle(controller, qtbot)
    shown = controller.preview
    group = next(g for g in shown["groups"] if g["key"] == "subtitles")
    # Ten translations, and the ten new files only they ask for.
    assert [(line["label"], line["count"]) for line in group["lines"]] == [
        ("Finished subtitles", 10),
        ("New files only subtitles ask for", 10),
    ]
    assert group["problems"] == []
    assert "Subtitles" not in shown["stays"]
    assert shown["count"] == sum(line["count"] for g in shown["groups"] for line in g["lines"])
    first = shown["rows"][0]
    assert [m["key"] for m in first["marks"]] == ["tracks", "names", "subtitles"]
    assert next(m for m in first["marks"] if m["key"] == "subtitles")["on"]


def test_work_no_engine_can_do_is_left_out_and_said_so(
    controller: WindowController, library: Library, qtbot: QtBot
) -> None:
    open_season(controller, library, qtbot)
    tracks_before = controller.workspace_tabs[1]["count"]
    states_before = [r["state"] for r in controller.preview["rows"]]
    add_language(controller, "de")
    controller.set_subtitle_choice("sync", "alass")
    settle(controller, qtbot)
    # No AI server answers here, so nothing is planned for subtitles and the track choices plan as before.
    assert controller.workspace_tabs[2]["count"] == 0
    assert controller.workspace_tabs[1]["count"] == tracks_before
    assert row(controller, "wanted")["note"] == ""
    assert row(controller, "model")["note"] == "Ollama is not running"
    assert row(controller, "sync")["note"] == ""  # no paired file is added, so nothing asks for a sync
    plan = controller.subtitles["files"][0]["plan"]
    assert [(p["code"], p["cannot"]) for p in plan] == [("DEU", "Ollama is not running")]
    shown = controller.preview
    group = next(g for g in shown["groups"] if g["key"] == "subtitles")
    assert group["lines"] == []
    assert group["problems"] == [
        "Ollama is not running, so 10 subtitles are left out. The rest of each file goes on without them."
    ]
    # Left out is not a look: the files go on with their other changes.
    assert [r["state"] for r in shown["rows"]] == states_before


def test_a_file_that_cannot_get_its_subtitle_needs_a_look_and_says_why(
    controller: WindowController, qtbot: QtBot
) -> None:
    sample = neutral_library()
    first = sample.items[0]
    bare = replace(first.file, tracks=tuple(t for t in first.file.tracks if t.kind is not TrackKind.SUBTITLE))
    library = replace(sample, items=(replace(first, file=bare), *sample.items[1:]))
    open_season(controller, library, qtbot, episode=0)
    add_language(controller, "de")
    settle(controller, qtbot)
    plan = controller.subtitles["files"][0]["plan"]
    assert [(p["code"], p["cannot"]) for p in plan] == [("DEU", "no subtitle to translate from")]
    row = controller.preview["rows"][0]
    assert (row["state"], row["warning"]) == ("look", "DEU subtitle cannot be made: no subtitle to translate from")
    assert controller.preview["rows"][1]["state"] == "in"


def test_the_place_draws_without_warnings(
    load: Any, controller: WindowController, library: Library, qt_warnings: Any, qtbot: QtBot
) -> None:
    load()
    open_season(controller, library, qtbot)
    controller.set_subtitle_choice("approval", "every")
    controller.set_subtitle_choice("output", "new-file")
    add_language(controller, "de")
    settle(controller, qtbot)
    load.window.setProperty("place", "subtitles")
    assert load() == []
    controller.set_subtitle_choice("sync", "alass")
    assert load() == []
    controller.set_subtitle_choice("sync", "ffsubsync")
    assert load() == []
    assert shown(load, "syncSetting_ffsubsync.max_offset") is not None
    # With the audio as the reference, the rows that need a text step aside and the line under them says so.
    controller.pick_reference("audio")
    settle(controller, qtbot)
    assert load() == []
    note = shown(load, "subtitleRowsHidden")
    qtbot.waitUntil(lambda: note is not None and note.isVisible())
    assert not shown(load, "subtitleRow_lines").isVisible()  # type: ignore[union-attr]
    assert shown(load, "subtitleRow_sync").isVisible()  # type: ignore[union-attr]
    load.window.setProperty("place", "preview")
    assert load() == []
    assert qt_warnings() == []


def test_subtitles_written_beside_ask_for_no_new_file_and_name_their_file(
    engines: WindowController, library: Library, qtbot: QtBot
) -> None:
    controller = engines
    open_season(controller, library, qtbot)
    add_language(controller, "de")
    controller.set_subtitle_choice("output", "new-file")
    settle(controller, qtbot)
    output = row(controller, "output")
    assert output["value"] == "new-file"
    assert [c["label"] for c in output["choices"]] == [
        "Into the video",
        "Beside, replacing the file",
        "Beside, as a new file",
    ]
    assert "subtitles.output" in controller.field_marks
    first = library.items[0].file.path
    (plan,) = controller.subtitles["files"][0]["plan"]
    assert plan["steps"] == f"translate → {first.stem}.de.srt"
    group = next(g for g in controller.preview["groups"] if g["key"] == "subtitles")
    # Ten translations, and no new video for them.
    assert [(line["label"], line["count"]) for line in group["lines"]] == [("Finished subtitles", 10)]
    detail = controller.preview["rows"][0]["detail"]
    sentences = [line["text"] for line in detail if line["label"] == "Subtitle files"]
    assert sentences == [f"German: written beside the video as {first.stem}.de.srt."]
    assert next(line for line in detail if line["label"] == "File")["after"] == "Stays as it is"


def test_a_translation_says_where_cleanup_runs_in_the_file_list_and_review(
    engines: WindowController, library: Library, qtbot: QtBot
) -> None:
    controller = engines
    open_season(controller, library, qtbot)
    add_language(controller, "de")
    controller.set_subtitle_choice("output", "new-file")
    settle(controller, qtbot)

    def said() -> tuple[str, list[str]]:
        plan = next(p for p in controller.subtitles["files"][0]["plan"] if p["code"] == "DEU")
        detail = controller.preview["rows"][0]["detail"]
        cleanup = [line["text"] for line in detail if line["label"] == "Cleanup" and "German" in line["text"]]
        return plan["steps"].split(" → ")[0], cleanup

    # Nothing cleans either side, and Preview says so: the reference's hearing-impaired text would be translated.
    assert said() == (
        "translate",
        ["No rule set cleans the reference before it is translated · No rule set cleans the German translation"],
    )
    controller.add_rule_set("no-sdh")
    settle(controller, qtbot)
    assert said() == (
        "clean the reference · translate · clean",
        [
            "The reference is cleaned with Hearing impaired before it is translated · German is cleaned with"
            " Hearing impaired"
        ],
    )


def test_the_translate_row_translates_always_and_names_the_ai_file(
    engines: WindowController, library: Library, qtbot: QtBot
) -> None:
    controller = engines
    open_season(controller, library, qtbot)
    add_language(controller, "de")
    controller.set_subtitle_choice("output", "new-file")
    controller.set_subtitle_choice("translate", "always")
    settle(controller, qtbot)
    translate = row(controller, "translate")
    assert translate["value"] == "always"
    assert [c["label"] for c in translate["choices"]] == ["When missing", "Always", "Never"]
    assert "subtitles.translate" in controller.field_marks
    first = library.items[0].file.path
    (plan,) = controller.subtitles["files"][0]["plan"]
    assert plan["steps"] == f"translate → {first.stem}_ai.de.srt"
    # Turkish, which the episodes have already, is translated next to it.
    add_language(controller, "tr")
    settle(controller, qtbot)
    turkish = next(p for p in controller.subtitles["files"][0]["plan"] if p["code"] == "TUR")
    assert turkish["steps"] == f"translate · next to the existing one → {first.stem}_ai.tr.srt"


def test_a_bad_new_file_text_blocks_the_subtitle_plans_and_says_why(
    engines: WindowController, library: Library, qtbot: QtBot
) -> None:
    controller = engines
    open_season(controller, library, qtbot)
    assert controller.save_profile_as("Series") == ""
    controller.settings.open("profiles")
    controller.settings.set_new_file_text("a/b")
    add_language(controller, "de")
    controller.set_subtitle_choice("output", "new-file")
    settle(controller, qtbot)
    assert controller.workspace_tabs[2]["count"] == 0
    group = next(g for g in controller.preview["groups"] if g["key"] == "subtitles")
    assert group["problems"][0].startswith("The text for new subtitle files")


def shown(load: Any, name: str) -> QQuickItem | None:
    """The item of that name among the visible children of the window: delegates of a Repeater are not found by
    `findChild`, which walks the object tree."""
    pending = [load.window.contentItem()]
    while pending:
        item = pending.pop()
        if item.objectName() == name:
            return item
        pending.extend(item.childItems())
    return None


def fields(controller: WindowController) -> dict[str, dict[str, Any]]:
    return {f["key"]: f for f in row(controller, "sync")["settings"]}


def test_the_sync_row_shows_the_engines_settings_by_place(
    engines: WindowController, library: Library, qtbot: QtBot
) -> None:
    controller = engines
    open_season(controller, library, qtbot)
    season = controller.tree.index_of(str(library.items[2].file.path)).parent()
    controller.select(season.parent())
    assert "settings" in row(controller, "sync")
    assert row(controller, "sync")["settings"] == []  # no engine chosen: nothing to set
    controller.set_subtitle_choice("sync", "ffsubsync")
    shown = fields(controller)
    assert list(shown) == [
        "ffsubsync.in_sync_below",
        "ffsubsync.unsure_below",
        "ffsubsync.off_speech_beyond",
        "ffsubsync.max_offset",
        "ffsubsync.framerate",
        "ffsubsync.vad",
    ]
    # Nothing set: the engine's own value is the placeholder, the field is empty and unmarked.
    low = shown["ffsubsync.unsure_below"]
    assert (low["value"], low["placeholder"], low["own"], low["number"]) == ("", "0.1", False, True)
    assert [c["key"] for c in shown["ffsubsync.vad"]["choices"]] == ["", "auditok"]
    controller.set_setting("ffsubsync.max_offset", "30")
    controller.set_setting("ffsubsync.in_sync_below", "soon")  # no number: not taken
    controller.set_setting("ffsubsync.in_sync_below", "-1")
    controller.set_setting("ffsubsync.vad", "auditok")
    shown = fields(controller)
    assert (shown["ffsubsync.max_offset"]["value"], shown["ffsubsync.max_offset"]["own"]) == ("30", True)
    assert shown["ffsubsync.in_sync_below"]["value"] == ""
    assert shown["ffsubsync.vad"]["current"] == "auditok"
    # The season receives them, marked, with the show's value as the placeholder.
    controller.select(season)
    settle(controller, qtbot)
    received = fields(controller)["ffsubsync.max_offset"]
    assert (received["value"], received["placeholder"], received["own"]) == ("", "30", False)
    assert received["mark"] == {"from": "From the show", "over": ""}
    # Its own value overrides, and emptying the field gives the show's back.
    controller.set_setting("ffsubsync.max_offset", "90")
    own = fields(controller)["ffsubsync.max_offset"]
    assert (own["value"], own["own"], own["mark"]["over"]) == ("90", True, "Overrides the show")
    controller.set_setting("ffsubsync.max_offset", "")
    assert fields(controller)["ffsubsync.max_offset"]["own"] is False
    assert fields(controller)["ffsubsync.max_offset"]["placeholder"] == "30"
    # Following the show again on the Sync row takes the season's own settings away with its engine.
    controller.set_setting("ffsubsync.max_offset", "90")
    controller.follow_subtitles("sync")
    assert fields(controller)["ffsubsync.max_offset"]["own"] is False
    # Another engine shows its thresholds and its own settings, keyed by its name; alass gives no score, so it has no
    # score threshold.
    controller.set_subtitle_choice("sync", "alass")
    assert list(fields(controller)) == [
        "alass.in_sync_below",
        "alass.off_speech_beyond",
        "alass.splits",
        "alass.split_penalty",
    ]
    assert fields(controller)["alass.splits"]["choices"][1]["label"] == "One shift for the whole file"
    controller.set_subtitle_choice("sync", "lapse")
    assert [f["label"] for f in row(controller, "sync")["settings"]][1:] == [
        "Unsure below (score)",
        "Off the speech beyond (seconds)",
        "What to fix",
        "Sure from (sigma)",
    ]


def test_a_field_of_the_engines_settings_is_typed_into_and_read_again(
    load: Any, controller: WindowController, library: Library, qtbot: QtBot
) -> None:
    load()
    open_season(controller, library, qtbot)
    controller.set_subtitle_choice("sync", "ffsubsync")
    settle(controller, qtbot)
    load.window.setProperty("place", "subtitles")
    load()
    field = shown(load, "syncSetting_ffsubsync.max_offset")
    assert field is not None

    def type_in(text: str) -> None:
        field.setProperty("text", text)
        QMetaObject.invokeMethod(field, "editingFinished")
        load()

    # A decimal comma is read as a point, a word is refused and the field shows what is kept, and emptying it gives
    # the engine's own value back.
    type_in("1,5")
    assert fields(controller)["ffsubsync.max_offset"]["value"] == "1.5"
    assert field.property("text") == "1.5"
    type_in("soon")
    assert fields(controller)["ffsubsync.max_offset"]["value"] == "1.5"
    assert field.property("text") == "1.5"
    type_in("")
    assert fields(controller)["ffsubsync.max_offset"]["own"] is False
    assert field.property("text") == ""
    assert field.property("placeholderText") == "60"


def test_kept_names_are_typed_on_the_show_and_taken_back_on_a_season(
    engines: WindowController, library: Library, qtbot: QtBot
) -> None:
    controller = engines
    open_season(controller, library, qtbot)
    season = controller.tree.index_of(str(library.items[2].file.path)).parent()
    controller.select(season.parent())
    controller.add_translation_name("  Town\n Square ")
    controller.add_translation_name("   ")
    qtbot.waitUntil(lambda: [item["label"] for item in row(controller, "names")["items"]] == ["Town Square"])
    names = row(controller, "names")
    show = library.items[2].identity.show
    assert (names["kept"], names["title"], names["title_kept"]) == (f"{show} is kept", show, True)
    assert names["help"] == "subtitles_names"
    # The title can be taken out here and kept again; it never shows as a chip.
    controller.toggle_title_name()
    qtbot.waitUntil(lambda: row(controller, "names")["title_kept"] is False)
    assert row(controller, "names")["kept"] == f"{show} is translated here"
    assert [item["label"] for item in row(controller, "names")["items"]] == ["Town Square"]
    controller.toggle_title_name()
    qtbot.waitUntil(lambda: row(controller, "names")["title_kept"] is True)

    controller.select(season)
    qtbot.waitUntil(lambda: row(controller, "names")["items"][0]["mark"]["from"] == "From the show")
    assert row(controller, "names")["items"][0]["off"] is False
    controller.toggle_subtitle_item("names", "Town Square")
    qtbot.waitUntil(lambda: row(controller, "names")["items"][0]["off"] is True)
    assert row(controller, "names")["items"][0]["mark"]["over"] == "Overrides the show"


def lines_fields(controller: WindowController) -> dict[str, dict[str, Any]]:
    return {f["key"]: f for f in row(controller, "lines")["settings"]}


def test_the_lines_row_shows_the_chosen_way_s_settings_by_place(
    engines: WindowController, library: Library, qtbot: QtBot
) -> None:
    controller = engines
    open_season(controller, library, qtbot)
    season = controller.tree.index_of(str(library.items[2].file.path)).parent()
    controller.select(season.parent())
    assert row(controller, "lines")["settings"] == []  # as they are: nothing to set
    controller.set_subtitle_choice("lines", "resplit")
    timing = [
        "timing.longest_line",
        "timing.two_lines_from",
        "timing.smallest_overlap",
        "timing.punctuation",
        "timing.heard",
    ]
    assert list(lines_fields(controller)) == timing
    shown = lines_fields(controller)
    assert (shown["timing.longest_line"]["placeholder"], shown["timing.longest_line"]["label"]) == (
        "42",
        "Longest line (characters)",
    )
    assert [c["key"] for c in shown["timing.punctuation"]["choices"]] == ["", "weak", "strong"]
    # With AI adds its own window, its default translation's window in Settings.
    controller.set_subtitle_choice("lines", "ai")
    assert list(lines_fields(controller)) == [*timing, "ai.window"]
    assert lines_fields(controller)["ai.window"]["placeholder"] == "40"
    # A value out of its range is not taken; one in it is, and the season receives it.
    controller.set_setting("timing.longest_line", "10")
    assert lines_fields(controller)["timing.longest_line"]["value"] == ""
    controller.set_setting("timing.longest_line", "37")
    controller.set_setting("timing.smallest_overlap", "0,5")  # a decimal comma
    controller.set_setting("timing.punctuation", "strong")
    shown = lines_fields(controller)
    assert (shown["timing.longest_line"]["value"], shown["timing.smallest_overlap"]["value"]) == ("37", "0.5")
    assert shown["timing.punctuation"]["current"] == "strong"
    controller.select(season)
    settle(controller, qtbot)
    received = lines_fields(controller)["timing.longest_line"]
    assert (received["value"], received["placeholder"], received["mark"]["from"]) == ("", "37", "From the show")
    # Following the show again on the Lines row takes the season's own settings away with its way.
    controller.set_setting("timing.longest_line", "50")
    controller.follow_subtitles("lines")
    assert lines_fields(controller)["timing.longest_line"]["own"] is False


def test_heard_words_reach_the_season_which_can_take_use_back(
    engines: WindowController, library: Library, qtbot: QtBot
) -> None:
    controller = engines
    open_season(controller, library, qtbot)
    season = controller.tree.index_of(str(library.items[2].file.path)).parent()
    controller.select(season.parent())
    controller.set_subtitle_choice("lines", "resplit")
    heard = lines_fields(controller)["timing.heard"]
    assert (heard["label"], [c["key"] for c in heard["choices"]], heard["current"]) == (
        "Heard words",
        ["use", "off"],
        "use",
    )
    assert [c["label"] for c in heard["choices"]] == ["Use", "Don't use"]
    controller.set_setting("timing.heard", "off")
    controller.select(season)
    settle(controller, qtbot)
    received = lines_fields(controller)["timing.heard"]
    assert (received["current"], received["own"], received["mark"]["from"]) == ("off", False, "From the show")
    # Use is a value of its own: the season takes it back over the show's Don't use.
    controller.set_setting("timing.heard", "use")
    own = lines_fields(controller)["timing.heard"]
    assert (own["current"], own["own"], own["mark"]["over"]) == ("use", True, "Overrides the show")


def test_heard_words_without_the_model_show_use_greyed_with_get_it(
    engines: WindowController, library: Library, qtbot: QtBot
) -> None:
    controller = engines
    open_season(controller, library, qtbot)
    controller.set_subtitle_choice("lines", "resplit")
    heard = lines_fields(controller)["timing.heard"]
    use = heard["choices"][0]
    assert (use["enabled"], use["get"]) == (False, "speech")
    assert use["tip"] == "Speech to text is not installed. Click to get it."
    assert heard["note"].startswith("Speech to text is not installed.")
    assert 'href="speech"' in heard["note"]
    assert "enabled" not in heard["choices"][1]
    found = DependencyStatus("speech", State.FOUND, Path("speech") / "model.bin")
    controller.found._set_statuses({**program_statuses(), "speech": found})
    settle(controller, qtbot)
    heard = lines_fields(controller)["timing.heard"]
    assert "enabled" not in heard["choices"][0]
    assert "note" not in heard


def test_an_engine_whose_program_is_missing_is_greyed_and_named(
    engines: WindowController, library: Library, qtbot: QtBot
) -> None:
    controller = engines
    open_season(controller, library, qtbot)
    controller.set_subtitle_choice("sync", "alass")
    settle(controller, qtbot)
    # Neither alass nor lapse was found; the place keeps the engine it holds, shown chosen but greyed.
    choices = {c["key"]: c for c in row(controller, "sync")["choices"]}
    assert row(controller, "sync")["value"] == "alass"
    alass = choices["alass"]
    assert (alass["enabled"], alass["tip"], alass["get"]) == (False, "alass not found. Click to get it.", "alass")
    assert choices["lapse"]["enabled"] is False
    assert "enabled" not in choices[""]
    assert ("enabled" not in choices["ffsubsync"]) == FfsubsyncAdapter.available()
    # Once the program is found, the engine can be picked.
    found = DependencyStatus("alass", State.FOUND, Path("alass") / "alass-cli", version="2.0.0")
    controller.found._set_statuses({**program_statuses(), "alass": found})
    settle(controller, qtbot)
    choices = {c["key"]: c for c in row(controller, "sync")["choices"]}
    assert "enabled" not in choices["alass"]
    assert choices["lapse"]["enabled"] is False


def test_every_choice_and_setting_of_the_rows_explains_itself_on_hover(
    engines: WindowController, library: Library, qtbot: QtBot
) -> None:
    controller = engines
    open_season(controller, library, qtbot)
    seen = []
    for engine in ("ffsubsync", "alass", "lapse"):
        controller.set_subtitle_choice("sync", engine)
        controller.set_subtitle_choice("lines", "resplit")
        for shown in controller.subtitles["rows"]:
            for choice in shown.get("choices", []):
                seen.append(choice["tip"])
            for field in shown.get("settings", []):
                seen.append(field["tip"])
                seen.extend(choice["tip"] for choice in field.get("choices", []))
    assert seen
    # A key missing from the catalog comes back as the key itself.
    assert not [tip for tip in seen if not tip or tip.endswith(".tip")]


def hidden(controller: WindowController) -> set[str]:
    return {r["key"] for r in controller.subtitles["rows"] if r["hidden"]}


def test_rows_no_file_can_act_on_step_aside_by_each_file_s_own_place(
    engines: WindowController, library: Library, qtbot: QtBot
) -> None:
    controller = engines
    open_season(controller, library, qtbot)
    episode = controller.tree.index_of(str(library.items[2].file.path))
    sibling = controller.tree.index_of(str(library.items[3].file.path))
    show = episode.parent().parent()
    controller.select(show)
    controller.set_subtitle_choice("lines", "resplit")
    controller.set_subtitle_choice("approval", "translations")
    controller.pick_reference("audio")
    settle(controller, qtbot)
    assert hidden(controller) == {"translate", "names", "lines", "model"}
    # Translations first waits for nothing here, so the row shows Mux at once.
    assert row(controller, "approval")["value"] == ""
    assert controller.subtitles["hidden"].startswith("Translate, Kept names, Lines and Translate with hidden")
    translations = next(c for c in row(controller, "approval")["choices"] if c["key"] == "translations")
    assert translations["enabled"] is False
    assert translations["tip"] == "Nothing is translated here: the reference is the audio or Translate is Never."
    # The hidden value is kept.
    assert row(controller, "lines")["value"] == "resplit"

    # One episode chooses a subtitle: it shows Lines with the value the show gives it.
    controller.select(episode)
    controller.pick_reference("automatic")
    settle(controller, qtbot)
    assert hidden(controller) == set()
    assert (row(controller, "lines")["value"], row(controller, "lines")["received"]) == ("resplit", True)
    # The show and the season are mixed now, so they keep every row; the sibling still steps aside.
    for place in (show, episode.parent()):
        controller.select(place)
        settle(controller, qtbot)
        assert hidden(controller) == set()
        assert controller.subtitles["hidden"] == ""
    controller.select(sibling)
    settle(controller, qtbot)
    assert hidden(controller) == {"translate", "names", "lines", "model"}


def test_translate_never_hides_the_rows_only_translation_uses(
    engines: WindowController, library: Library, qtbot: QtBot
) -> None:
    controller = engines
    open_season(controller, library, qtbot)
    add_language(controller, "de")
    controller.set_subtitle_choice("approval", "translations")
    controller.set_subtitle_choice("translate", "never")
    settle(controller, qtbot)
    assert hidden(controller) == {"names", "model"}
    assert (
        controller.subtitles["hidden"]
        == "Kept names and Translate with hidden: nothing here is translated. Their values are kept."
    )
    assert not any(p["steps"].startswith("translate") for p in controller.subtitles["files"][0]["plan"])
    translations = next(c for c in row(controller, "approval")["choices"] if c["key"] == "translations")
    assert translations["enabled"] is False
    # Re-splitting with AI uses the model too, so its row comes back.
    controller.set_subtitle_choice("lines", "ai")
    settle(controller, qtbot)
    assert hidden(controller) == {"names"}
    assert controller.subtitles["hidden"] == "Kept names hidden: nothing here is translated. Its value is kept."


def test_the_timing_row_fills_in_the_defaults_when_it_fixes_and_an_emptied_field_leaves_its_part(
    engines: WindowController, library: Library, qtbot: QtBot
) -> None:
    controller = engines
    open_season(controller, library, qtbot)
    assert row(controller, "timing")["settings"] == []
    controller.set_subtitle_choice("timing", "fix")
    fields = {f["key"]: f for f in row(controller, "timing")["settings"]}
    assert {k: f["value"] for k, f in fields.items()} == {
        "shortest": "1",
        "fastest": "25",
        "gap": "0.08",
        "overlaps": "cut",
    }
    assert fields["overlaps"]["current"] == "cut"
    controller.set_setting("shortest", "")
    fields = {f["key"]: f for f in row(controller, "timing")["settings"]}
    assert fields["shortest"]["value"] == ""
    assert fields["shortest"]["placeholder"] == "not lengthened"
    controller.set_setting("overlaps", "sideways")  # not a choice: not taken
    assert controller.workspace.batches.profile(controller.workspace.key).for_stage("subtitles").timing_values == {
        "fastest": "25",
        "gap": "0.08",
        "overlaps": "cut",
    }
