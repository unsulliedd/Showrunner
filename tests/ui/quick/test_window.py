"""The window controller and the library tree it hands to QML."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest
from PySide6.QtCore import QByteArray, QUrl
from PySide6.QtWidgets import QApplication
from pytestqt.qtbot import QtBot

from showrunner.app.library.library import Library, LibraryLoad
from showrunner.app.library.loader import LibraryLoader
from showrunner.app.profiles.store import ProfileStore
from showrunner.app.settings.app_settings import load_settings, save_settings
from showrunner.app.storage.paths import workspace_path
from showrunner.tools.probe import Programs
from showrunner.ui.quick import workspace
from showrunner.ui.quick.folders import local_paths
from showrunner.ui.quick.library import KIND, LABEL, NUMBER, PROBLEM, ROW_ID, SUMMARY
from showrunner.ui.quick.window import WindowController

from .conftest import COMMENTARY


def select_path(controller: WindowController, path: Path) -> None:
    controller.select(controller.tree.index_of(str(path)))


def test_programs_are_checked_in_the_background(controller: WindowController, qtbot: QtBot) -> None:
    assert [row["state"] for row in controller.programs] == ["checking", "checking"]
    controller.start()
    qtbot.waitUntil(lambda: controller.programs[0]["state"] != "checking")
    mkvtoolnix, ffmpeg = controller.programs
    assert (mkvtoolnix["found"], mkvtoolnix["status"]) == (True, "MKVToolNix 88.0")
    assert (ffmpeg["found"], ffmpeg["status"]) == (False, "FFmpeg not found")


def test_get_it_opens_programs_and_a_change_there_checks_again(
    controller: WindowController, opened: list[str], qtbot: QtBot
) -> None:
    controller.get_program("ffmpeg")
    assert opened == ["ffmpeg"]
    with qtbot.waitSignal(controller.programs_changed):
        controller.settings.programs.statuses_changed.emit()


def test_the_tree_draws_from_named_roles(controller: WindowController, library: Library) -> None:
    controller.model.set_library(library)
    tree = controller.tree
    seventh = tree.index_of(str(library.items[6].file.path))
    assert seventh.data(KIND) == "episode"
    assert (seventh.data(NUMBER), seventh.data(LABEL), seventh.data(SUMMARY)) == ("07", "Episode Seven", "tur")
    assert seventh.data(PROBLEM) == "change"
    show = tree.index_of(seventh.parent().parent().data(ROW_ID))
    assert (show.data(LABEL), show.data(SUMMARY), show.data(PROBLEM)) == ("Show Name (2020)", "18", "")
    assert tree.columnCount() == 1
    assert controller.needs_look == 1


def test_the_filter_and_needs_a_look_narrow_the_tree(controller: WindowController, library: Library) -> None:
    controller.model.set_library(library)
    controller.filter_text = "Third"
    assert controller.tree.index_of(str(library.items[-1].file.path)).isValid()
    assert not controller.tree.index_of(str(library.items[0].file.path)).isValid()
    controller.filter_text = ""
    controller.needs_look_only = True
    assert controller.tree.index_of(str(library.items[6].file.path)).isValid()
    assert not controller.tree.index_of(str(library.items[5].file.path)).isValid()


def test_an_episode_opens_its_own_place(controller: WindowController, library: Library) -> None:
    controller.model.set_library(library)
    select_path(controller, library.items[2].file.path)
    assert controller.has_batch
    assert controller.batch_kind == "episode"
    assert controller.batch["over"] == "Show Name (2020) · Season 1"
    assert controller.batch["title"] == "Episode Three"
    assert len(controller.overview["rows"]) == 1
    assert controller.selected == str(library.items[2].file.path)
    assert controller.selected_index.isValid()
    assert controller.side_tabs("overview") == [
        {"key": "inspector", "count": -1},
        {"key": "chapters", "count": 8},
        {"key": "attachments", "count": 2},
    ]
    assert controller.side_tabs("preview") == []
    assert [tab["key"] for tab in controller.workspace_tabs][:5] == [
        "overview",
        "tracks",
        "subtitles",
        "names",
        "preview",
    ]


def test_groups_open_their_batch(controller: WindowController, library: Library) -> None:
    controller.model.set_library(library)
    episode = controller.tree.index_of(str(library.items[0].file.path))
    controller.select(episode.parent())
    assert (controller.batch_kind, controller.batch["title"]) == ("season", "Season 1")
    controller.select(episode.parent().parent())
    assert (controller.batch_kind, controller.batch["title"]) == ("show", "Show Name (2020)")
    movie = controller.tree.index_of(str(library.items[-1].file.path))
    controller.select(movie)
    assert controller.batch_kind == "movie"
    controller.select(movie.parent())
    assert (controller.batch_kind, controller.batch["title"]) == ("movies", "Movies")


def test_the_header_is_built_once_per_selection(
    controller: WindowController, library: Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    built: list[str] = []
    heading = workspace.heading
    monkeypatch.setattr(workspace, "heading", lambda key, items: (built.append(key.kind.value), heading(key, items))[1])
    controller.model.set_library(library)
    season = controller.tree.index_of(str(library.items[0].file.path)).parent()
    controller.select(season)
    first = controller.batch
    controller.toggle_keep(COMMENTARY)  # an edit: QML reads the header again, which stays as it was
    assert controller.batch == first
    assert built.count("season") == 1
    controller.select(season.parent())
    assert controller.batch["title"] == "Show Name (2020)"
    assert built.count("show") == 1


def test_the_pill_switches_the_selected_batch(controller: WindowController, library: Library) -> None:
    ProfileStore().duplicate("Default", "Series")
    controller.model.set_library(library)
    assert controller.profile == "Default"
    select_path(controller, library.items[0].file.path)
    assert "Series" in controller.profiles
    controller.switch_profile("Series")
    assert controller.profile == "Series"
    select_path(controller, library.items[-1].file.path)
    assert controller.profile == "Default"


def test_an_edited_batch_is_discarded_before_it_switches(controller: WindowController, library: Library) -> None:
    ProfileStore().duplicate("Default", "Series")
    controller.model.set_library(library)
    select_path(controller, library.items[0].file.path)
    assert controller.workspace.key is not None
    copy = controller.batches.copy(controller.workspace.key)
    copy.set_options("tracks", type(copy.profile.options["tracks"])(flags_from_names=False))
    assert controller.profile_edited
    controller.switch_profile("Series")
    assert controller.profile == "Default"
    controller.discard_profile()
    assert not controller.profile_edited
    controller.switch_profile("Series")
    assert controller.profile == "Series"


def test_panel_sizes_are_kept_in_the_settings(controller: WindowController) -> None:
    assert controller.panel_state("columns").isEmpty()
    controller.save_panel_state("columns", QByteArray(b"\x00\x01state"))
    assert bytes(controller.panel_state("columns").data()) == b"\x00\x01state"
    assert "columns" in load_settings().value.panel_sizes


def test_the_height_of_the_tracks_box_is_kept_in_the_settings(controller: WindowController) -> None:
    assert controller.overview_tracks_height() == 0
    controller.save_overview_tracks_height(280)
    assert controller.overview_tracks_height() == 280
    assert load_settings().value.overview_tracks_height == 280
    assert load_settings().value.panel_sizes == {}  # a setting of its own, not a panel's saved state


def test_the_height_of_the_subtitle_settings_is_kept_in_the_settings(controller: WindowController) -> None:
    assert controller.subtitles_rows_height() == 0
    controller.save_subtitles_rows_height(240)
    assert controller.subtitles_rows_height() == 240
    assert load_settings().value.subtitles_rows_height == 240
    assert load_settings().value.overview_tracks_height == 0  # apart from the tracks box's height


def test_the_subtitle_list_column_widths_are_kept_in_the_settings(controller: WindowController) -> None:
    assert (controller.subtitles_file_width(), controller.subtitles_now_width()) == (0, 0)
    controller.save_subtitles_columns(320, 140)
    assert (controller.subtitles_file_width(), controller.subtitles_now_width()) == (320, 140)
    assert load_settings().value.subtitles_rows_height == 0  # apart from the settings box's height


def test_only_local_urls_are_read(tmp_path: Path) -> None:
    file = tmp_path / "x.mkv"
    urls = [
        QUrl.fromLocalFile(str(tmp_path)),
        QUrl("https://example.com/a.mkv"),
        QUrl.fromLocalFile(str(file)).toString(),
    ]
    assert local_paths(urls) == [tmp_path, file]


def test_a_dropped_folder_loads_and_is_remembered(qtbot: QtBot, tmp_path: Path, opened: list[str]) -> None:
    folder = tmp_path / "media" / "Show Name (2020)"
    video = folder / "Season 1" / "Show Name - S01E01.mkv"
    video.parent.mkdir(parents=True)
    video.write_bytes(b"x")
    loader = LibraryLoader(programs=Programs(None, None, None))
    controller = WindowController(loader=loader, get_program=opened.append)
    with qtbot.waitSignal(controller.library_changed):
        controller.add_urls([QUrl.fromLocalFile(str(folder))])
    controller.add_urls([QUrl.fromLocalFile(str(folder))])  # a second drop while reading is ignored
    qtbot.waitUntil(lambda: not controller.busy)
    assert controller.loaded
    assert controller.has_batch
    assert [entry["name"] for entry in controller.recent] == ["Show Name (2020)"]

    controller.save_workspace()
    settings = load_settings().value
    assert settings.last_folders == [str(folder)]
    assert list(settings.recent_folders) == [str(folder)]
    assert json.loads(workspace_path().read_text(encoding="utf-8"))["format"] == 2

    again = WindowController(loader=LibraryLoader(programs=Programs(None, None, None)), get_program=opened.append)
    with qtbot.waitSignal(again.library_changed):
        again.restore_workspace()
    qtbot.waitUntil(lambda: not again.busy)
    assert again.model.library.items[0].file.path == video
    # The row that was selected opens again: the show, not its first episode alone.
    assert again.selected == controller.selected
    assert again.batch_kind == controller.batch_kind == "show"


def test_a_second_load_refreshes_the_selected_batch(controller: WindowController, library: Library) -> None:
    season = library.items[:10]
    controller.folders._on_loaded(LibraryLoad(items=season[:2]))
    controller.select(controller.tree.index_of(str(season[0].file.path)).parent())
    assert controller.batch["facts"].startswith("2 episodes")
    selected = controller.selected
    controller.folders._on_loaded(LibraryLoad(items=season[2:]))
    assert controller.selected == selected
    assert controller.batch["facts"].startswith("10 episodes")


def test_the_status_bar_says_how_a_load_ended(controller: WindowController) -> None:
    assert controller.job_text == "No jobs running"
    controller.folders._on_loaded(LibraryLoad())
    assert controller.job_text == "No new videos found."
    controller.folders._on_failed(OSError("denied"))
    assert controller.job_text == "The folder could not be read: denied"


def test_the_window_comes_back_where_it_was_and_inside_a_screen(qapp: QApplication) -> None:
    controller = WindowController(screens=lambda: [(0, 0, 1920, 1040)])
    assert controller.window_state() == {}
    controller.save_window_state(100, 80, 1200, 800, False)
    assert controller.window_state() == {"x": 100, "y": 80, "width": 1200, "height": 800, "maximized": False}
    controller.save_window_state(2500, 80, 1200, 800, True)  # the screen it was on is gone
    assert controller.window_state() == {"x": 360, "y": 120, "width": 1200, "height": 800, "maximized": True}
    assert load_settings().value.window_geometry == "2500,80,1200,800,1"
    controller.deleteLater()


def test_a_damaged_or_old_window_place_is_ignored(controller: WindowController) -> None:
    save_settings(replace(load_settings().value, window_geometry="g"))
    assert controller.window_state() == {}


def test_closing_the_folder_goes_back_to_home_and_starts_the_next_time_there(
    controller: WindowController, library: Library, tmp_path: Path
) -> None:
    controller.close_folder()  # nothing is open: nothing happens
    controller.model.set_library(library)
    controller.folders._recent = {str(tmp_path): "2026-01-01T00:00:00"}
    controller.select(controller.tree.index(0, 0))
    controller.save_workspace()
    assert controller.loaded
    assert controller.has_batch
    controller.close_folder()
    assert not controller.loaded
    assert not controller.has_batch
    assert controller.selected == ""
    assert controller.change_count == 0
    settings = load_settings().value
    assert (settings.last_folders, settings.last_selection) == ([], "")
    assert list(settings.recent_folders) == [str(tmp_path)]
    controller.save_workspace()  # leaving the window afterwards does not bring the folder back
    assert load_settings().value.last_folders == []


def test_the_folder_stays_open_while_a_batch_is_being_applied(controller: WindowController, library: Library) -> None:
    controller.model.set_library(library)
    controller.run._applying = object()  # type: ignore[assignment]
    controller.close_folder()
    assert controller.loaded
    controller.run._applying = None


def test_a_recent_folder_is_removed_from_the_list_only(controller: WindowController, tmp_path: Path) -> None:
    kept, gone = tmp_path / "Show Name (2020)", tmp_path / "Movie Name (2019)"
    kept.mkdir()
    gone.mkdir()
    controller.folders._recent = {str(kept): "2026-01-02T00:00:00", str(gone): "2026-01-01T00:00:00"}
    controller.remove_recent(str(gone))
    assert [entry["name"] for entry in controller.recent] == ["Show Name (2020)"]
    assert list(load_settings().value.recent_folders) == [str(kept)]
    assert gone.is_dir()
    controller.remove_recent(str(gone))  # a second removal changes nothing
    assert [e["key"] for e in controller.recent_actions()] == ["open", "remove"]


def test_the_palette_offers_to_close_only_an_open_folder(controller: WindowController, library: Library) -> None:
    def keys() -> list[object]:
        controller.palette_query = "close all folders"
        return [e["key"] for e in controller.palette]

    assert "close_folder" not in keys()
    controller.model.set_library(library)
    assert "close_folder" in keys()
    controller.palette_run("action", "close_folder")
    assert not controller.loaded
