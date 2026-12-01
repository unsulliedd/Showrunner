"""The Reference row of the Subtitles place, the files that name the reference they work against, and the Lines panel
showing a text track of the video."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from pytestqt.qtbot import QtBot

from showrunner.app.dependencies.service import mkvpropedit_from, programs_from
from showrunner.app.jobs.results import ResultStore
from showrunner.app.jobs.stages import pipeline
from showrunner.core.cue import Cue
from showrunner.core.language import Language
from showrunner.core.track import SubtitleProperties, Track, TrackKind
from showrunner.stages.subtitles import NoStarts, ReferenceTrack, Step, StepKind, SubtitlePlan, Wanted
from showrunner.ui.quick import lines as lines_module
from showrunner.ui.quick.preview import unavailable_text, works_against
from showrunner.ui.quick.subtitles import unavailable
from showrunner.ui.quick.window import WindowController

from .conftest import ENGINES, never, program_statuses
from .test_choices import open_season, settle

CUES = [Cue(1, 2, "(DOOR SLAMS)\nWhere were you?"), Cue(3, 4, "Fine.")]


@pytest.fixture(autouse=True)
def videos_under_tmp(library: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The sample library's paths are relative, so its videos are real (empty) files under the test's folder: a track
    is read from a video that is there, and its stamp is the file's."""
    monkeypatch.chdir(tmp_path)
    for item in library.items:
        item.file.path.parent.mkdir(parents=True, exist_ok=True)
        item.file.path.write_bytes(b"matroska")


def reference_row(controller: WindowController) -> dict[str, Any]:
    return next(r for r in controller.subtitles["rows"] if r["key"] == "reference")


def test_the_row_offers_the_groups_of_the_batch_and_says_what_automatic_found(
    controller: WindowController, library: Any, qtbot: QtBot
) -> None:
    open_season(controller, library, qtbot)
    row = reference_row(controller)
    assert [p["key"] for p in row["pick"]] == ["automatic", "0", "1", "2", "3", "audio"]
    # The text files beside the videos are offered too, said apart from the tracks.
    assert [p["text"] for p in row["pick"][1:5]] == [
        "English SubRip (SDH) · 10 files",
        "English SubRip · 10 files",
        "Turkish SubRip (Forced) · 9 files",
        "Turkish SubRip file beside the video · 10 files",
    ]
    assert (row["text"], row["fallbacks"]) == ("Automatic", "")
    # English text tracks come first, and the SDH one is the first of them in every file.
    assert row["found"] == "English SubRip (SDH) in 10 files"


def test_a_chosen_group_a_file_lacks_falls_back_and_the_row_names_the_file(
    controller: WindowController, library: Any, qtbot: QtBot
) -> None:
    open_season(controller, library, qtbot)
    controller.pick_reference("2")
    settle(controller, qtbot)
    row = reference_row(controller)
    assert row["text"] == "Turkish SubRip (Forced)"
    assert row["found"] == "Turkish SubRip (Forced) in 9 files · English SubRip (SDH) in 07"
    assert row["fallbacks"] == "07 has no Turkish SubRip (Forced): English SubRip (SDH) used"
    assert row["own"] is True
    assert controller.field_marks["subtitles.reference"] == {"from": "", "over": ""}

    controller.pick_reference("audio")
    assert (reference_row(controller)["text"], reference_row(controller)["fallbacks"]) == ("The audio", "")
    controller.pick_reference("automatic")
    assert reference_row(controller)["text"] == "Automatic"


def test_a_chosen_paired_file_group_is_the_reference_in_every_file_that_has_one(
    controller: WindowController, library: Any, qtbot: QtBot
) -> None:
    open_season(controller, library, qtbot)
    controller.pick_reference("3")
    settle(controller, qtbot)
    row = reference_row(controller)
    assert row["text"] == "Turkish SubRip file beside the video"
    assert (row["found"], row["fallbacks"]) == (
        "Turkish SubRip file beside the video in 10 files",
        "",
    )


def test_a_file_that_works_against_the_reference_names_it(
    engines: WindowController, library: Any, qtbot: QtBot
) -> None:
    controller = engines
    open_season(controller, library, qtbot)
    controller.workspace.set_options(
        "subtitles",
        replace(
            controller.workspace.batches.profile(controller.workspace.key).for_stage("subtitles"),
            languages={"de": Wanted.WANTED},
        ),
    )
    settle(controller, qtbot)
    first = controller.subtitles["files"][0]
    assert first["reference"] == "Works against: English SubRip (SDH), starts at the speech"
    assert [(p["code"], p["steps"]) for p in first["plan"]] == [("DEU", "translate")]


@pytest.fixture
def tracks_read(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    asked: list[str] = []

    def read(mkvextract: Path, video: Path, track: Any, language: Language | None, cancel: Any = None) -> list[Cue]:
        asked.append(f"{video.name}:{track.id}")
        return CUES

    monkeypatch.setattr(lines_module, "track_cues", read)
    return asked


def test_the_lines_panel_shows_a_text_track_read_in_the_background(
    controller: WindowController, library: Any, qtbot: QtBot, tracks_read: list[str]
) -> None:
    open_season(controller, library, qtbot)
    controller.focus_file(str(library.items[0].file.path))
    assert [entry["label"] for entry in controller.lines["languages"]] == [
        "TUR",
        "ENG SubRip",
        "ENG SubRip",
        "TUR SubRip",
    ]
    controller.pick_lines_file(1)
    qtbot.waitUntil(lambda: len(controller.lines["rows"]) == 2)
    assert tracks_read == ["Show.Name.S01E01.mkv:4"]
    assert controller.lines["file"] == "English SubRip (SDH)"
    assert controller.lines["summary"].startswith("No cleanup is planned")
    # The lines are kept: showing the track again takes nothing out of the video again.
    controller.pick_lines_file(0)
    controller.pick_lines_file(1)
    assert len(controller.lines["rows"]) == 2
    assert len(tracks_read) == 1


def test_the_rule_editor_tests_against_a_track_once_it_is_read(
    controller: WindowController, library: Any, qtbot: QtBot, tracks_read: list[str]
) -> None:
    open_season(controller, library, qtbot)
    controller.focus_file(str(library.items[0].file.path))
    controller.pick_lines_file(1)
    qtbot.waitUntil(lambda: len(controller.lines["rows"]) == 2)
    loaded = controller.lines_panel.loaded()
    assert loaded is not None
    cues, language, name = loaded
    assert (cues, language, name) == (CUES, Language("eng"), "English SubRip (SDH)")


def test_a_track_that_cannot_be_read_says_so(
    controller: WindowController, library: Any, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*args: Any, **kwargs: Any) -> list[Cue]:
        raise ValueError("not a subtitle")

    monkeypatch.setattr(lines_module, "track_cues", fail)
    open_season(controller, library, qtbot)
    controller.focus_file(str(library.items[0].file.path))
    controller.pick_lines_file(1)
    qtbot.waitUntil(lambda: controller.lines["empty"].endswith("could not be read out of the video."))
    assert controller.lines["rows"] == []


def test_review_names_the_reference_a_file_works_against(engines: WindowController, library: Any, qtbot: QtBot) -> None:
    controller = engines
    open_season(controller, library, qtbot)
    controller.workspace.set_options(
        "subtitles",
        replace(
            controller.workspace.batches.profile(controller.workspace.key).for_stage("subtitles"),
            languages={"de": Wanted.WANTED},
        ),
    )
    settle(controller, qtbot)
    detail = controller.preview["rows"][0]["detail"]
    assert [line["text"] for line in detail if line["label"] == "Reference"] == [
        "Works against: English SubRip (SDH), starts at the speech."
    ]


def test_reading_work_whose_program_is_missing_says_which_program() -> None:
    assert unavailable("ocr") == "Reading a picture subtitle needs Tesseract and its language data"
    assert unavailable("reference") == "Reading a subtitle track needs MKVToolNix's mkvextract"
    assert unavailable_text("ocr", 1).startswith(
        "Reading a picture subtitle needs Tesseract and its language data, so 1"
    )
    assert unavailable_text("ocr", 3).startswith(
        "Reading picture subtitles needs Tesseract and its language data, so 3"
    )
    assert unavailable_text("sync", 3).startswith("Sync is not available in this version yet")


def test_the_reference_row_sets_how_its_starts_move_by_place(
    controller: WindowController, library: Any, qtbot: QtBot
) -> None:
    open_season(controller, library, qtbot)
    shown = {f["key"]: f for f in reference_row(controller)["settings"]}
    assert list(shown) == ["starts", "longest_move", "sounds", "text", "audio"]
    # Nothing set: the measured default as the placeholder, the choice on its empty value.
    assert (shown["longest_move"]["value"], shown["longest_move"]["placeholder"]) == ("", "2.0")
    assert [c["label"] for c in shown["starts"]["choices"]] == ["At the speech", "As the reference has them"]
    assert [c["label"] for c in shown["sounds"]["choices"]] == ["Leave out", "Keep"]
    assert [c["label"] for c in shown["text"]["choices"]] == ["As it is", "Keep"]
    controller.set_setting("longest_move", "soon")  # no number: not taken
    controller.set_setting("longest_move", "2,5")  # a decimal comma is a point
    controller.set_setting("starts", "as-they-are")
    controller.set_setting("sounds", "keep")
    controller.set_setting("text", "keep")
    shown = {f["key"]: f for f in reference_row(controller)["settings"]}
    assert (shown["longest_move"]["value"], shown["starts"]["current"]) == ("2.5", "as-they-are")
    options = controller.workspace.batches.profile(controller.workspace.key).for_stage("subtitles")
    assert options.reference_settings == {
        "longest_move": "2.5",
        "starts": "as-they-are",
        "sounds": "keep",
        "text": "keep",
    }
    # The audio has no cues to move.
    controller.pick_reference("audio")
    assert reference_row(controller)["settings"] == []


def test_review_says_how_many_starts_moved_or_why_they_stay(tmp_path: Path) -> None:
    track = Track(2, TrackKind.SUBTITLE, "S_TEXT/UTF8", Language("eng"), subtitle=SubtitleProperties())
    store = ResultStore(tmp_path)
    starts = Step(StepKind.STARTS, settings=(("audio", "0"), ("channels", "6")))
    plan = SubtitlePlan(tmp_path / "video.mkv", reference=ReferenceTrack(track, starts=starts))
    assert works_against(plan, store) == "English SubRip, starts at the speech"
    moved = store.starts(plan)
    moved.parent.mkdir(parents=True)
    moved.with_name(moved.name + ".starts.json").write_text('{"moved": 41, "median": 0.4}', encoding="utf-8")
    assert (
        works_against(plan, store) == "English SubRip, starts at the speech · moved 41 starts, by 0.40 s at the median"
    )
    stays = SubtitlePlan(tmp_path / "video.mkv", reference=ReferenceTrack(track, no_starts=NoStarts.FFMPEG))
    assert works_against(stays, store) == (
        "English SubRip · Starts at the speech needs ffmpeg: the starts stay as the reference has them"
    )


def _without_ffmpeg(statuses: Any) -> Any:
    kinds = [kind for kind in ENGINES if kind is not StepKind.STARTS]
    return pipeline(programs_from(statuses), mkvpropedit_from(statuses), runners=dict.fromkeys(kinds, never))


def test_the_row_says_the_starts_move_only_where_the_plans_move_them(
    engines: WindowController, qapp: Any, library: Any, qtbot: QtBot
) -> None:
    german = {"de": Wanted.WANTED}
    for controller, found, note in (
        (engines, "English SubRip (SDH) in 10 files · starts at the speech", ""),
        (
            WindowController(statuses=program_statuses, make_pipeline=_without_ffmpeg),
            "English SubRip (SDH) in 10 files",
            "Starts at the speech needs ffmpeg: the starts stay as the reference has them",
        ),
    ):
        open_season(controller, library, qtbot)
        options = controller.workspace.batches.profile(controller.workspace.key).for_stage("subtitles")
        controller.workspace.set_options("subtitles", replace(options, languages=german))
        settle(controller, qtbot)
        assert (reference_row(controller)["found"], reference_row(controller)["note"]) == (found, note)
        if controller is not engines:
            controller.deleteLater()


def test_the_speech_is_read_from_a_chosen_audio_group_and_a_file_without_it_says_so(
    engines: WindowController, library: Any, qtbot: QtBot
) -> None:
    controller = engines
    open_season(controller, library, qtbot)
    options = controller.workspace.batches.profile(controller.workspace.key).for_stage("subtitles")
    controller.workspace.set_options("subtitles", replace(options, languages={"de": Wanted.WANTED}))
    settle(controller, qtbot)
    audio = {f["key"]: f for f in reference_row(controller)["settings"]}["audio"]
    # The batch's audio groups but the commentary, with Automatic first.
    assert [c["label"] for c in audio["choices"]] == [
        "Automatic",
        "English Dolby Digital Plus 5.1 · 10 files",
        "Turkish Dolby Digital Plus 5.1 · 9 files",
        "English AAC 2.0 · 1 file",
    ]
    assert (audio["current"], audio["own"]) == ("", False)
    controller.set_setting("audio", "1")
    settle(controller, qtbot)
    audio = {f["key"]: f for f in reference_row(controller)["settings"]}["audio"]
    assert (audio["current"], audio["own"]) == ("1", True)
    # Episode Seven has no Turkish audio: Automatic's English is read there, and the row says so.
    assert reference_row(controller)["fallbacks"] == (
        "07 has none of the chosen audio: the speech is read from English Dolby Digital Plus 5.1"
    )
    controller.set_setting("audio", "")
    settle(controller, qtbot)
    assert reference_row(controller)["fallbacks"] == ""
